<script lang="ts">
  import { config, router } from "@inertiajs/svelte";
  import ChevronLeft from "@lucide/svelte/icons/chevron-left";
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import type { Attachment } from "svelte/attachments";

  import { AppLink } from "@/components/shared";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props {
    page: number;
    total: number;
    limit: number;
    maxOffset?: number | null;
    buildPageUrl: (targetPage: number) => string;
  }

  let { page, total, limit, maxOffset = null, buildPageUrl }: Props = $props();
  const uid = $props.id();
  const p = $derived(i18n.t.search.pagination);
  const currentUrl = $derived(buildPageUrl(page));
  let jumpDraft = $derived.by(() => (void currentUrl, String(page)));

  const rawPages = $derived(limit > 0 ? Math.ceil(total / limit) : 0);
  const maxPages = $derived(
    maxOffset !== null && limit > 0 ? Math.max(1, Math.ceil(maxOffset / limit)) : null,
  );
  const totalPages = $derived(maxPages !== null ? Math.min(rawPages, maxPages) : rawPages);
  const nextHref = $derived(page < totalPages ? buildPageUrl(page + 1) : null);
  const fmtTotal = $derived(i18n.num(totalPages));
  const jumpDirty = $derived(/^\d+$/.test(jumpDraft.trim()) && jumpDraft.trim() !== String(page));

  const pageTokens = $derived.by(() => {
    if (totalPages <= 1) return [];
    const nums = [...new Set([1, page - 1, page, page + 1, totalPages])]
      .filter((n) => n >= 1 && n <= totalPages)
      .toSorted((a, b) => a - b);
    return nums.flatMap((n, i) => (i > 0 && n - nums[i - 1]! > 1 ? [-nums[i - 1]!, n] : [n]));
  });

  const prefetchNext: Attachment<HTMLElement> = (nav) => {
    const href = nextHref;
    const saveData =
      typeof navigator !== "undefined" &&
      (navigator as Navigator & { readonly connection?: { readonly saveData?: boolean } })
        .connection?.saveData;
    if (href === null || typeof IntersectionObserver === "undefined" || saveData) return;
    const obs = new IntersectionObserver(
      (entries) => {
        if (!entries.some((e) => e.isIntersecting)) return;
        obs.disconnect();
        router.prefetch(href, { method: "get" }, { cacheFor: config.get("prefetch.cacheFor") });
      },
      { rootMargin: "200px 0px" },
    );
    obs.observe(nav);
    return () => obs.disconnect();
  };

  function submitJump(e: SubmitEvent): void {
    e.preventDefault();
    const n = /^\d+$/.test(jumpDraft.trim()) ? Number.parseInt(jumpDraft.trim(), 10) : Number.NaN;
    const target = Number.isSafeInteger(n) ? Math.max(1, Math.min(totalPages, n)) : page;
    if (target === page) jumpDraft = String(page);
    else router.visit(buildPageUrl(target), { method: "get" });
  }
</script>

{#snippet navBtn(dir: "prev" | "next", mobile: boolean)}
  {const ok = $derived(dir === "prev" ? page > 1 : page < totalPages)}
  {const label = $derived(dir === "prev" ? p.previous : p.next)}
  {const cls = $derived(
    cn(
      "ui-btn gap-1",
      mobile ? "h-auto min-h-11 min-w-11 min-[420px]:px-3" : "h-9 rounded-md",
      !ok &&
        "border-disabled-pill-border bg-disabled-pill text-disabled-pill-foreground select-none hover:bg-disabled-pill",
    ),
  )}
  {#snippet body()}
    {#if dir === "prev"}<ChevronLeft class="size-4" aria-hidden="true" />{/if}
    <span class={mobile ? "hidden min-[420px]:inline" : undefined}>{label}</span>
    {#if dir === "next"}<ChevronRight class="size-4" aria-hidden="true" />{/if}
  {/snippet}
  {#if ok}
    <AppLink
      href={buildPageUrl(dir === "prev" ? page - 1 : page + 1)}
      prefetch
      aria-label={mobile ? label : undefined}
      class={cls}
    >
      {@render body()}
    </AppLink>
  {:else}
    <a role="link" aria-disabled="true" aria-label={mobile ? label : undefined} class={cls}>
      {@render body()}
    </a>
  {/if}
{/snippet}

{#snippet jumpForm(mobile: boolean)}
  {const id = $derived(`${uid}-jump-${mobile ? "m" : "d"}`)}
  <form onsubmit={submitJump} class={cn("flex items-center gap-1.5", mobile && "min-w-0")}>
    <label class="sr-only" for={id}>{p.jumpLabel}</label>
    <input
      {id}
      type="text"
      inputmode="numeric"
      pattern="[0-9]*"
      autocomplete="off"
      bind:value={jumpDraft}
      class={cn(
        "ui-input text-center font-mono tabular-nums",
        mobile ? "h-11 w-12 px-1.5 text-sm font-medium" : "h-9 w-16 rounded-md px-2 text-xs",
      )}
    />
    {#if mobile}<span class="ui-meta shrink-0">{i18n.fmt(p.jumpOf, { total: fmtTotal })}</span>{/if}
    {#if !mobile || jumpDirty}
      <button
        type="submit"
        data-variant={mobile ? "primary" : "subtle"}
        class={cn(
          "ui-btn",
          mobile ? "h-auto min-h-11 font-semibold" : "h-9 rounded-md border-border",
        )}
      >
        {p.jumpButton}
      </button>
    {/if}
  </form>
{/snippet}

{#if totalPages > 1}
  <nav {@attach prefetchNext} aria-label={p.ariaLabel} class="border-t border-border-subtle pt-4">
    <div class="flex items-center justify-between gap-1.5 sm:hidden">
      {@render navBtn("prev", true)}{@render jumpForm(true)}{@render navBtn("next", true)}
    </div>
    <div class="hidden sm:flex sm:flex-wrap sm:items-center sm:justify-between sm:gap-3">
      <div class="flex flex-wrap items-center gap-1">
        {@render navBtn("prev", false)}
        {#each pageTokens as tok (tok)}
          {#if tok < 0}
            <span
              aria-hidden="true"
              class="ui-meta inline-flex h-9 items-center px-1.5 select-none"
            >
              …
            </span>
          {:else}
            <AppLink
              href={buildPageUrl(tok)}
              prefetch
              aria-current={tok === page ? "page" : undefined}
              data-active={tok === page ? "" : undefined}
              class="ui-btn h-9 min-w-9 rounded-md font-mono tabular-nums"
            >
              {i18n.num(tok)}
            </AppLink>
          {/if}
        {/each}
        {@render navBtn("next", false)}
      </div>
      <div class="flex items-center gap-2.5">
        <span class="ui-meta">{i18n.fmt(p.pageOf, { page: i18n.num(page), total: fmtTotal })}</span>
        {#if totalPages > 5}{@render jumpForm(false)}{/if}
      </div>
    </div>
  </nav>
{/if}
