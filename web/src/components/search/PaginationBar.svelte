<script lang="ts">
  import { config, router } from "@inertiajs/svelte";
  import ChevronLeft from "@lucide/svelte/icons/chevron-left";
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import type { Attachment } from "svelte/attachments";

  import { AppLink } from "@/components/shared";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";

  interface Props {
    page: number;
    total: number;
    limit: number;
    maxOffset?: number | null;
    buildPageUrl: (targetPage: number) => string;
  }

  interface NavigatorConnectionInfo {
    readonly saveData?: boolean;
  }

  type PageToken =
    | { readonly kind: "page"; readonly number: number }
    | { readonly kind: "ellipsis"; readonly id: string };

  let { page, total, limit, maxOffset = null, buildPageUrl }: Props = $props();

  const uid = $props.id();
  const currentPageUrl = $derived(buildPageUrl(page));
  let jumpDraft = $derived.by(() => {
    void currentPageUrl;
    return String(page);
  });

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const numberFormatter = $derived(new Intl.NumberFormat(uiLang));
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
  const formattedTotalPages = $derived(numberFormatter.format(totalPages));
  const trimmedJump = $derived(jumpDraft.trim());
  const isJumpDirty = $derived(
    trimmedJump.length > 0 && /^\d+$/.test(trimmedJump) && trimmedJump !== String(page),
  );

  const pageTokens = $derived.by<readonly PageToken[]>(() => {
    if (totalPages <= 1) {
      return [];
    }
    const raw = [1, page - 1, page, page + 1, totalPages]
      .filter((p) => p >= 1 && p <= totalPages)
      .toSorted((a, b) => a - b);
    const out: PageToken[] = [];
    let prev: number | null = null;
    for (const current of raw) {
      if (current === prev) {
        continue;
      }
      if (prev !== null && current - prev > 1) {
        out.push({ kind: "ellipsis", id: `ellipsis-${prev}-${current}` });
      }
      out.push({ kind: "page", number: current });
      prev = current;
    }
    return out;
  });

  function isSaveDataEnabled(): boolean {
    if (typeof navigator === "undefined" || !("connection" in navigator)) {
      return false;
    }
    const conn = (navigator as Navigator & { readonly connection?: NavigatorConnectionInfo })
      .connection;
    return conn?.saveData === true;
  }

  const prefetchNextOnVisible: Attachment<HTMLElement> = (navEl) => {
    const href = nextPageHref;
    if (href === null || typeof IntersectionObserver === "undefined" || isSaveDataEnabled()) {
      return;
    }
    let prefetched = false;
    const observer = new IntersectionObserver(
      (entries) => {
        if (prefetched || !entries.some((entry) => entry.isIntersecting)) {
          return;
        }
        prefetched = true;
        observer.disconnect();
        router.prefetch(href, { method: "get" }, { cacheFor: config.get("prefetch.cacheFor") });
      },
      { rootMargin: "200px 0px" },
    );
    observer.observe(navEl);
    return () => {
      observer.disconnect();
    };
  };

  function handleJumpSubmit(event: SubmitEvent): void {
    event.preventDefault();
    const cleaned = jumpDraft.trim();
    if (!/^\d+$/.test(cleaned)) {
      jumpDraft = String(page);
      return;
    }
    const parsed = Number.parseInt(cleaned, 10);
    if (!Number.isSafeInteger(parsed)) {
      jumpDraft = String(page);
      return;
    }
    const clamped = Math.max(1, Math.min(totalPages, parsed));
    if (clamped === page) {
      jumpDraft = String(page);
      return;
    }
    router.visit(buildPageUrl(clamped), { method: "get" });
  }
</script>

{#if totalPages > 1}
  <nav
    {@attach prefetchNextOnVisible}
    aria-label={t.search.pagination.ariaLabel}
    class="border-t border-border-subtle pt-4"
  >
    <div class="flex items-center justify-between gap-1.5 sm:hidden">
      {#if page > 1}
        <AppLink
          href={buildPageUrl(page - 1)}
          prefetch
          aria-label={t.search.pagination.previous}
          class="inline-flex min-h-11 min-w-11 shrink-0 items-center justify-center gap-1 rounded-lg border border-border bg-card px-2.5 text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring min-[420px]:px-3"
        >
          <ChevronLeft class="size-4" aria-hidden="true" />
          <span class="hidden min-[420px]:inline">{t.search.pagination.previous}</span>
        </AppLink>
      {:else}
        <a
          role="link"
          aria-disabled="true"
          aria-label={t.search.pagination.previous}
          class="inline-flex min-h-11 min-w-11 shrink-0 items-center justify-center gap-1 rounded-lg border border-disabled-pill-border bg-disabled-pill px-2.5 text-xs font-medium text-disabled-pill-foreground select-none min-[420px]:px-3"
        >
          <ChevronLeft class="size-4" aria-hidden="true" />
          <span class="hidden min-[420px]:inline">{t.search.pagination.previous}</span>
        </a>
      {/if}

      <form onsubmit={handleJumpSubmit} class="flex min-w-0 items-center gap-1.5">
        <label class="sr-only" for={`${uid}-jump-mobile`}>{t.search.pagination.jumpLabel}</label>
        <input
          id={`${uid}-jump-mobile`}
          type="text"
          inputmode="numeric"
          pattern="[0-9]*"
          autocomplete="off"
          bind:value={jumpDraft}
          class="h-11 w-12 rounded-lg border border-input bg-card px-1.5 text-center font-mono text-sm font-medium text-foreground tabular-nums outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50"
        />
        <span class="shrink-0 font-mono text-xs text-muted-foreground tabular-nums">
          {formatMessage(t.search.pagination.jumpOf, { total: formattedTotalPages })}
        </span>
        {#if isJumpDirty}
          <button
            type="submit"
            class="inline-flex min-h-11 shrink-0 items-center rounded-lg bg-primary px-2.5 text-xs font-semibold text-primary-foreground transition-colors hover:bg-primary/90 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
          >
            {t.search.pagination.jumpButton}
          </button>
        {/if}
      </form>

      {#if page < totalPages}
        <AppLink
          href={buildPageUrl(page + 1)}
          prefetch
          aria-label={t.search.pagination.next}
          class="inline-flex min-h-11 min-w-11 shrink-0 items-center justify-center gap-1 rounded-lg border border-border bg-card px-2.5 text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring min-[420px]:px-3"
        >
          <span class="hidden min-[420px]:inline">{t.search.pagination.next}</span>
          <ChevronRight class="size-4" aria-hidden="true" />
        </AppLink>
      {:else}
        <a
          role="link"
          aria-disabled="true"
          aria-label={t.search.pagination.next}
          class="inline-flex min-h-11 min-w-11 shrink-0 items-center justify-center gap-1 rounded-lg border border-disabled-pill-border bg-disabled-pill px-2.5 text-xs font-medium text-disabled-pill-foreground select-none min-[420px]:px-3"
        >
          <span class="hidden min-[420px]:inline">{t.search.pagination.next}</span>
          <ChevronRight class="size-4" aria-hidden="true" />
        </a>
      {/if}
    </div>

    <div class="hidden sm:flex sm:flex-wrap sm:items-center sm:justify-between sm:gap-3">
      <div class="flex flex-wrap items-center gap-1">
        {#if page > 1}
          <AppLink
            href={buildPageUrl(page - 1)}
            prefetch
            class="inline-flex h-9 items-center gap-1 rounded-md border border-border bg-card px-2.5 text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
          >
            <ChevronLeft class="size-4" aria-hidden="true" />
            <span>{t.search.pagination.previous}</span>
          </AppLink>
        {:else}
          <a
            role="link"
            aria-disabled="true"
            class="inline-flex h-9 items-center gap-1 rounded-md border border-disabled-pill-border bg-disabled-pill px-2.5 text-xs font-medium text-disabled-pill-foreground select-none"
          >
            <ChevronLeft class="size-4" aria-hidden="true" />
            <span>{t.search.pagination.previous}</span>
          </a>
        {/if}

        {#each pageTokens as token (token.kind === "ellipsis" ? token.id : `page-${token.number}`)}
          {#if token.kind === "ellipsis"}
            <span
              aria-hidden="true"
              class="inline-flex h-9 items-center px-1.5 font-mono text-xs text-muted-foreground select-none"
            >
              …
            </span>
          {:else if token.number === page}
            <AppLink
              href={buildPageUrl(token.number)}
              prefetch
              aria-current="page"
              class="inline-flex h-9 min-w-9 items-center justify-center rounded-md bg-primary px-2.5 font-mono text-xs font-semibold text-primary-foreground tabular-nums focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
            >
              {numberFormatter.format(token.number)}
            </AppLink>
          {:else}
            <AppLink
              href={buildPageUrl(token.number)}
              prefetch
              class="inline-flex h-9 min-w-9 items-center justify-center rounded-md border border-border bg-card px-2.5 font-mono text-xs font-medium text-foreground tabular-nums transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
            >
              {numberFormatter.format(token.number)}
            </AppLink>
          {/if}
        {/each}

        {#if page < totalPages}
          <AppLink
            href={buildPageUrl(page + 1)}
            prefetch
            class="inline-flex h-9 items-center gap-1 rounded-md border border-border bg-card px-2.5 text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
          >
            <span>{t.search.pagination.next}</span>
            <ChevronRight class="size-4" aria-hidden="true" />
          </AppLink>
        {:else}
          <a
            role="link"
            aria-disabled="true"
            class="inline-flex h-9 items-center gap-1 rounded-md border border-disabled-pill-border bg-disabled-pill px-2.5 text-xs font-medium text-disabled-pill-foreground select-none"
          >
            <span>{t.search.pagination.next}</span>
            <ChevronRight class="size-4" aria-hidden="true" />
          </a>
        {/if}
      </div>

      <div class="flex items-center gap-2.5">
        <span class="font-mono text-xs text-muted-foreground tabular-nums">
          {formatMessage(t.search.pagination.pageOf, {
            page: numberFormatter.format(page),
            total: formattedTotalPages,
          })}
        </span>

        {#if totalPages > 5}
          <form onsubmit={handleJumpSubmit} class="flex items-center gap-1.5">
            <label class="sr-only" for={`${uid}-jump-desktop`}>
              {t.search.pagination.jumpLabel}
            </label>
            <input
              id={`${uid}-jump-desktop`}
              type="text"
              inputmode="numeric"
              pattern="[0-9]*"
              autocomplete="off"
              bind:value={jumpDraft}
              class="h-9 w-16 rounded-md border border-input bg-card px-2 text-center font-mono text-xs text-foreground tabular-nums outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50"
            />
            <button
              type="submit"
              class="inline-flex h-9 items-center rounded-md border border-border bg-surface-subtle px-2.5 text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
            >
              {t.search.pagination.jumpButton}
            </button>
          </form>
        {/if}
      </div>
    </div>
  </nav>
{/if}
