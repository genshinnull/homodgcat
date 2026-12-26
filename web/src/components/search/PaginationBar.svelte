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
  const currentPageUrl = $derived(buildPageUrl(page));
  let jumpDraft = $derived.by(() => (void currentPageUrl, String(page)));

  const rawTotalPages = $derived(limit > 0 ? Math.ceil(total / limit) : 0);
  const maxBrowsablePages = $derived(
    maxOffset !== null && limit > 0
      ? maxOffset === 0
        ? 1
        : Math.max(1, Math.ceil(maxOffset / limit))
      : null,
  );
  const totalPages = $derived(
    maxBrowsablePages !== null ? Math.min(rawTotalPages, maxBrowsablePages) : rawTotalPages,
  );
  const nextPageHref = $derived(page < totalPages ? buildPageUrl(page + 1) : null);
  const formattedTotalPages = $derived(i18n.num(totalPages));
  const isJumpDirty = $derived(/^\d+$/.test(jumpDraft.trim()) && jumpDraft.trim() !== String(page));

  const pageTokens = $derived.by(() => {
    if (totalPages <= 1) return [];
    const nums = [...new Set([1, page - 1, page, page + 1, totalPages])]
      .filter((n) => n >= 1 && n <= totalPages)
      .toSorted((a, b) => a - b);
    return nums.flatMap((n, i) => {
      const prev = nums[i - 1];
      return prev !== undefined && n - prev > 1
        ? [
            { kind: "ellipsis" as const, id: `e-${prev}-${n}` },
            { kind: "page" as const, number: n },
          ]
        : [{ kind: "page" as const, number: n }];
    });
  });

  const prefetchNextOnVisible: Attachment<HTMLElement> = (navEl) => {
    const href = nextPageHref;
    const saveData =
      typeof navigator !== "undefined" &&
      (navigator as Navigator & { readonly connection?: { readonly saveData?: boolean } })
        .connection?.saveData;
    if (href === null || typeof IntersectionObserver === "undefined" || saveData) return;
    let prefetched = false;
    const observer = new IntersectionObserver(
      (entries) => {
        if (prefetched || !entries.some((e) => e.isIntersecting)) return;
        prefetched = true;
        observer.disconnect();
        router.prefetch(href, { method: "get" }, { cacheFor: config.get("prefetch.cacheFor") });
      },
      { rootMargin: "200px 0px" },
    );
    observer.observe(navEl);
    return () => observer.disconnect();
  };

  function handleJumpSubmit(event: SubmitEvent): void {
    event.preventDefault();
    const cleaned = jumpDraft.trim();
    const parsed = /^\d+$/.test(cleaned) ? Number.parseInt(cleaned, 10) : Number.NaN;
    const clamped = Number.isSafeInteger(parsed) ? Math.max(1, Math.min(totalPages, parsed)) : page;
    if (clamped === page) jumpDraft = String(page);
    else router.visit(buildPageUrl(clamped), { method: "get" });
  }
</script>

{#snippet navButton(dir: "prev" | "next", mobile: boolean)}
  {const enabled = $derived(dir === "prev" ? page > 1 : page < totalPages)}
  {const label = $derived(dir === "prev" ? p.previous : p.next)}
  {const cls = $derived(
    cn(
      "inline-flex items-center gap-1 border px-2.5 text-xs font-medium",
      mobile
        ? "min-h-11 min-w-11 shrink-0 justify-center rounded-lg min-[420px]:px-3"
        : "h-9 rounded-md",
      enabled
        ? "border-border bg-card text-foreground transition-colors hover:bg-muted focus-visible:outline-offset-2"
        : "border-disabled-pill-border bg-disabled-pill text-disabled-pill-foreground select-none",
    ),
  )}
  {#snippet inner()}
    {#if dir === "prev"}<ChevronLeft class="size-4" aria-hidden="true" />{/if}
    <span class={mobile ? "hidden min-[420px]:inline" : undefined}>{label}</span>
    {#if dir === "next"}<ChevronRight class="size-4" aria-hidden="true" />{/if}
  {/snippet}
  {#if enabled}
    <AppLink
      href={buildPageUrl(dir === "prev" ? page - 1 : page + 1)}
      prefetch
      aria-label={mobile ? label : undefined}
      class={cls}
    >
      {@render inner()}
    </AppLink>
  {:else}
    <a role="link" aria-disabled="true" aria-label={mobile ? label : undefined} class={cls}>
      {@render inner()}
    </a>
  {/if}
{/snippet}

{#snippet jumpForm(mobile: boolean)}
  {const inputId = $derived(`${uid}-jump-${mobile ? "m" : "d"}`)}
  <form onsubmit={handleJumpSubmit} class={cn("flex items-center gap-1.5", mobile && "min-w-0")}>
    <label class="sr-only" for={inputId}>{p.jumpLabel}</label>
    <input
      id={inputId}
      type="text"
      inputmode="numeric"
      pattern="[0-9]*"
      autocomplete="off"
      bind:value={jumpDraft}
      class={cn(
        "border border-input bg-card text-center font-mono text-foreground tabular-nums outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50",
        mobile
          ? "h-11 w-12 rounded-lg px-1.5 text-sm font-medium"
          : "h-9 w-16 rounded-md px-2 text-xs",
      )}
    />
    {#if mobile}
      <span class="shrink-0 font-mono text-xs text-muted-foreground tabular-nums">
        {i18n.fmt(p.jumpOf, { total: formattedTotalPages })}
      </span>
    {/if}
    {#if !mobile || isJumpDirty}
      <button
        type="submit"
        class={cn(
          "inline-flex items-center px-2.5 text-xs transition-colors focus-visible:outline-offset-2",
          mobile
            ? "min-h-11 shrink-0 rounded-lg bg-primary font-semibold text-primary-foreground hover:bg-primary/90"
            : "h-9 rounded-md border border-border bg-surface-subtle font-medium text-foreground hover:bg-muted",
        )}
      >
        {p.jumpButton}
      </button>
    {/if}
  </form>
{/snippet}

{#if totalPages > 1}
  <nav
    {@attach prefetchNextOnVisible}
    aria-label={p.ariaLabel}
    class="border-t border-border-subtle pt-4"
  >
    <div class="flex items-center justify-between gap-1.5 sm:hidden">
      {@render navButton("prev", true)}
      {@render jumpForm(true)}
      {@render navButton("next", true)}
    </div>

    <div class="hidden sm:flex sm:flex-wrap sm:items-center sm:justify-between sm:gap-3">
      <div class="flex flex-wrap items-center gap-1">
        {@render navButton("prev", false)}
        {#each pageTokens as token (token.kind === "ellipsis" ? token.id : `page-${token.number}`)}
          {#if token.kind === "ellipsis"}
            <span
              aria-hidden="true"
              class="inline-flex h-9 items-center px-1.5 font-mono text-xs text-muted-foreground select-none"
            >
              …
            </span>
          {:else}
            <AppLink
              href={buildPageUrl(token.number)}
              prefetch
              aria-current={token.number === page ? "page" : undefined}
              class={cn(
                "inline-flex h-9 min-w-9 items-center justify-center rounded-md px-2.5 font-mono text-xs tabular-nums focus-visible:outline-offset-2",
                token.number === page
                  ? "bg-primary font-semibold text-primary-foreground"
                  : "border border-border bg-card font-medium text-foreground transition-colors hover:bg-muted",
              )}
            >
              {i18n.num(token.number)}
            </AppLink>
          {/if}
        {/each}
        {@render navButton("next", false)}
      </div>

      <div class="flex items-center gap-2.5">
        <span class="font-mono text-xs text-muted-foreground tabular-nums">
          {i18n.fmt(p.pageOf, { page: i18n.num(page), total: formattedTotalPages })}
        </span>
        {#if totalPages > 5}{@render jumpForm(false)}{/if}
      </div>
    </div>
  </nav>
{/if}
