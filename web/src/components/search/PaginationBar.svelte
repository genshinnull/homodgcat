<script lang="ts">
  import ChevronLeft from "@lucide/svelte/icons/chevron-left";
  import ChevronRight from "@lucide/svelte/icons/chevron-right";

  import { AppLink } from "@/components/shared";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";

  interface Props {
    page: number;
    total: number;
    limit: number;
    maxOffset?: number | null;
    buildPageUrl: (targetPage: number) => string;
  }

  let { page, total, limit, maxOffset = null, buildPageUrl }: Props = $props();

  type PageToken =
    | { readonly kind: "page"; readonly number: number }
    | { readonly kind: "ellipsis"; readonly id: string };

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const rawTotalPages = $derived(limit > 0 ? Math.ceil(total / limit) : 0);
  const totalPages = $derived(
    maxOffset !== null && limit > 0
      ? Math.min(rawTotalPages, Math.floor(maxOffset / limit) + 1)
      : rawTotalPages,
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
</script>

{#if totalPages > 1}
  <nav
    aria-label={t.search.pagination.ariaLabel}
    class="flex flex-wrap items-center justify-between gap-3 border-t border-border-subtle pt-4"
  >
    <div class="flex flex-wrap items-center gap-1">
      {#if page > 1}
        <AppLink
          href={buildPageUrl(page - 1)}
          prefetch
          class="inline-flex h-8 items-center gap-1 rounded-md border border-border bg-card px-2.5 text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        >
          <ChevronLeft class="size-4" aria-hidden="true" />
          <span>{t.search.pagination.previous}</span>
        </AppLink>
      {:else}
        <a
          role="link"
          aria-disabled="true"
          class="inline-flex h-8 items-center gap-1 rounded-md border border-disabled-pill-border bg-disabled-pill px-2.5 text-xs font-medium text-disabled-pill-foreground select-none"
        >
          <ChevronLeft class="size-4" aria-hidden="true" />
          <span>{t.search.pagination.previous}</span>
        </a>
      {/if}

      {#each pageTokens as token (token.kind === "ellipsis" ? token.id : `page-${token.number}`)}
        {#if token.kind === "ellipsis"}
          <span
            aria-hidden="true"
            class="inline-flex h-8 items-center px-1.5 font-mono text-xs text-muted-foreground select-none"
          >
            …
          </span>
        {:else if token.number === page}
          <AppLink
            href={buildPageUrl(token.number)}
            prefetch
            aria-current="page"
            class="inline-flex h-8 min-w-8 items-center justify-center rounded-md bg-primary px-2.5 font-mono text-xs font-semibold text-primary-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
          >
            {token.number}
          </AppLink>
        {:else}
          <AppLink
            href={buildPageUrl(token.number)}
            prefetch
            class="inline-flex h-8 min-w-8 items-center justify-center rounded-md border border-border bg-card px-2.5 font-mono text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
          >
            {token.number}
          </AppLink>
        {/if}
      {/each}

      {#if page < totalPages}
        <AppLink
          href={buildPageUrl(page + 1)}
          prefetch
          class="inline-flex h-8 items-center gap-1 rounded-md border border-border bg-card px-2.5 text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        >
          <span>{t.search.pagination.next}</span>
          <ChevronRight class="size-4" aria-hidden="true" />
        </AppLink>
      {:else}
        <a
          role="link"
          aria-disabled="true"
          class="inline-flex h-8 items-center gap-1 rounded-md border border-disabled-pill-border bg-disabled-pill px-2.5 text-xs font-medium text-disabled-pill-foreground select-none"
        >
          <span>{t.search.pagination.next}</span>
          <ChevronRight class="size-4" aria-hidden="true" />
        </a>
      {/if}
    </div>

    <span class="font-mono text-xs text-muted-foreground">
      {formatMessage(t.search.pagination.pageOf, { page, total: totalPages })}
    </span>
  </nav>
{/if}
