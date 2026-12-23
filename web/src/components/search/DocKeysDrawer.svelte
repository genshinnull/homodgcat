<script lang="ts" module>
  import type { SearchHit, TextSearchQueryState } from "@/generated/types";

  export interface DocKeysTarget {
    readonly hit: SearchHit;
    readonly state: TextSearchQueryState;
  }
</script>

<script lang="ts">
  import CircleX from "@lucide/svelte/icons/circle-x";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import RotateCw from "@lucide/svelte/icons/rotate-cw";
  import X from "@lucide/svelte/icons/x";
  import { onDestroy } from "svelte";
  import type { Attachment } from "svelte/attachments";

  import type { HistoryTarget } from "@/components/search/KeyHistoryDrawer.svelte";
  import KeyRow from "@/components/search/KeyRow.svelte";
  import { Badge } from "@/components/ui/badge";
  import { Button } from "@/components/ui/button";
  import type { DocKeysResponse, HydratedKey } from "@/generated/types";
  import { buildDuplicateNodeRefKeys } from "@/lib/dialogue-url.ts";
  import { computeDocKeysWindow, DOC_KEYS_DEFER_AFTER_INDEX } from "@/lib/doc-keys.ts";
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import { buildDocKeysHelperUrl } from "@/lib/search-url.ts";

  interface Props {
    target: DocKeysTarget | null;
    shortSha: string;
    hasChannelDialogue?: boolean;
    maxDocKeysOffset: number | null;
    onClose: () => void;
    onOpenHistory: (target: HistoryTarget) => void;
  }

  interface LoadedKeysState {
    readonly key: string;
    readonly extra: readonly HydratedKey[];
    readonly total: number | null;
    readonly exhausted: boolean;
    readonly loading: boolean;
    readonly error: boolean;
  }

  let {
    target,
    shortSha,
    hasChannelDialogue = true,
    maxDocKeysOffset,
    onClose,
    onOpenHistory,
  }: Props = $props();

  let loadedState = $state.raw<LoadedKeysState | null>(null);
  let copiedId = $state<string | null>(null);
  let pointerDownOutside = false;
  let copyTimer: ReturnType<typeof setTimeout> | null = null;
  let activeController: AbortController | null = null;
  let scrollContainer: HTMLDivElement | null = null;
  let destroyed = false;

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const numberFormatter = $derived(new Intl.NumberFormat(uiLang));

  const targetKey = $derived(
    target === null
      ? null
      : buildDocKeysHelperUrl(target.hit, target.state, shortSha, 0, 1, hasChannelDialogue),
  );
  const activeLoaded = $derived(
    targetKey !== null && loadedState !== null && loadedState.key === targetKey
      ? loadedState
      : null,
  );
  const allKeys = $derived<readonly HydratedKey[]>(
    target === null ? [] : [...target.hit.keys, ...(activeLoaded?.extra ?? [])],
  );
  const allDuplicateNodeKeys = $derived(
    buildDuplicateNodeRefKeys(allKeys.flatMap((k) => k.dialogue_refs ?? [])),
  );
  const totalKeys = $derived(
    target === null ? 0 : (activeLoaded?.total ?? target.hit.total_key_count),
  );
  const initialWindow = $derived(
    target === null
      ? null
      : computeDocKeysWindow(
          target.hit.keys.length,
          target.hit.keys.length,
          target.hit.total_key_count,
          maxDocKeysOffset,
        ),
  );
  const windowSummary = $derived(
    target === null
      ? null
      : computeDocKeysWindow(allKeys.length, target.hit.keys.length, totalKeys, maxDocKeysOffset),
  );

  const isInitialLoading = $derived(
    target !== null && activeLoaded === null && (initialWindow?.nextBatchSize ?? 0) > 0,
  );
  const isLoading = $derived(isInitialLoading || (activeLoaded?.loading ?? false));
  const isError = $derived(activeLoaded?.error ?? false);
  const isExhausted = $derived(activeLoaded?.exhausted ?? false);
  const canLoadMore = $derived(
    windowSummary !== null && windowSummary.nextBatchSize > 0 && !isExhausted,
  );
  const primaryLang = $derived<"zh-Hans" | "en">(target?.hit.locale === "CHS" ? "zh-Hans" : "en");
  const readableTitle = $derived(target?.hit.keys[0]?.readable_title ?? null);
  const textPreview = $derived(
    target === null ? "" : target.hit.text.slice(0, 320).replace(/\s+/g, " ").trim(),
  );

  const loadMoreLabel = $derived.by(() => {
    if (windowSummary === null || windowSummary.nextBatchSize <= 0) {
      return "";
    }
    const count = numberFormatter.format(windowSummary.nextBatchSize);
    const remaining = numberFormatter.format(windowSummary.browsableRemaining);
    const isFinalBatch = windowSummary.nextBatchSize >= windowSummary.browsableRemaining;
    if (windowSummary.isTruncatedByCap) {
      const cap = numberFormatter.format(windowSummary.browsableTotal);
      if (isFinalBatch) {
        return formatMessage(t.search.keysDrawer.loadMoreFinalCapped, { count, cap });
      }
      return formatMessage(t.search.keysDrawer.loadMoreCapped, { count, remaining, cap });
    }
    if (isFinalBatch) {
      if (windowSummary.nextBatchSize === 1) {
        return t.search.keysDrawer.loadMoreFinalSingle;
      }
      return formatMessage(t.search.keysDrawer.loadMoreFinal, { count });
    }
    return formatMessage(t.search.keysDrawer.loadMore, { count, remaining });
  });

  function abortActiveFetch(): void {
    if (activeController !== null) {
      activeController.abort();
      activeController = null;
    }
  }

  onDestroy(() => {
    destroyed = true;
    if (copyTimer !== null) {
      clearTimeout(copyTimer);
      copyTimer = null;
    }
    abortActiveFetch();
  });

  function mergeFreshKeys(
    existing: readonly HydratedKey[],
    incoming: readonly HydratedKey[],
  ): HydratedKey[] {
    const seen = new Set(existing.map((item) => item.text_key));
    return incoming.filter((item) => !seen.has(item.text_key));
  }

  async function copyToClipboard(id: string, value: string): Promise<void> {
    if (typeof navigator === "undefined" || !navigator.clipboard?.writeText) {
      return;
    }
    try {
      await navigator.clipboard.writeText(value);
      if (destroyed) {
        return;
      }
      copiedId = id;
      if (copyTimer !== null) {
        clearTimeout(copyTimer);
      }
      copyTimer = setTimeout(() => {
        copiedId = null;
        copyTimer = null;
      }, 1800);
    } catch {
      return;
    }
  }

  function handleOpenKeyHistory(textKey: string): void {
    if (target === null) {
      return;
    }
    onOpenHistory({
      textKey,
      textSource: target.hit.text_source,
      locale: target.hit.locale,
      secondaryLocale: target.state.secondary_locale,
      channel: target.state.channel,
    });
  }

  async function fetchNextBatch(): Promise<void> {
    if (target === null || targetKey === null || windowSummary === null) {
      return;
    }
    if (isLoading || isExhausted || windowSummary.nextBatchSize <= 0) {
      return;
    }
    const currentTarget = target;
    const reqKey = targetKey;
    const baseExtra = activeLoaded?.extra ?? [];
    const baseTotal = activeLoaded?.total ?? null;
    const offset = currentTarget.hit.keys.length + baseExtra.length;
    const limit = windowSummary.nextBatchSize;

    abortActiveFetch();
    const controller = new AbortController();
    activeController = controller;

    loadedState = {
      key: reqKey,
      extra: baseExtra,
      total: baseTotal,
      exhausted: false,
      loading: true,
      error: false,
    };

    try {
      const url = buildDocKeysHelperUrl(
        currentTarget.hit,
        currentTarget.state,
        shortSha,
        offset,
        limit,
        hasChannelDialogue,
      );
      const response = await fetch(url, {
        headers: { Accept: "application/json" },
        signal: controller.signal,
      });
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      const data = (await response.json()) as DocKeysResponse;
      if (controller.signal.aborted || destroyed || targetKey !== reqKey) {
        return;
      }
      const combined = [...currentTarget.hit.keys, ...baseExtra];
      const fresh = mergeFreshKeys(combined, data.keys);
      loadedState = {
        key: reqKey,
        extra: fresh.length > 0 ? [...baseExtra, ...fresh] : baseExtra,
        total: data.total,
        exhausted: data.keys.length === 0 || fresh.length === 0,
        loading: false,
        error: false,
      };
    } catch {
      if (controller.signal.aborted || destroyed || targetKey !== reqKey) {
        return;
      }
      loadedState = {
        key: reqKey,
        extra: baseExtra,
        total: baseTotal,
        exhausted: false,
        loading: false,
        error: true,
      };
    } finally {
      if (activeController === controller) {
        activeController = null;
      }
    }
  }

  const syncInitialFetch: Attachment<HTMLDialogElement> = () => {
    const currentTarget = target;
    const reqKey = targetKey;
    const init = initialWindow;
    if (currentTarget === null || reqKey === null || init === null || init.nextBatchSize <= 0) {
      return;
    }
    abortActiveFetch();
    const controller = new AbortController();
    activeController = controller;
    const url = buildDocKeysHelperUrl(
      currentTarget.hit,
      currentTarget.state,
      shortSha,
      currentTarget.hit.keys.length,
      init.nextBatchSize,
      hasChannelDialogue,
    );
    void fetch(url, {
      headers: { Accept: "application/json" },
      signal: controller.signal,
    })
      .then(async (response) => {
        if (!response.ok) {
          throw new Error(`HTTP ${response.status}`);
        }
        return (await response.json()) as DocKeysResponse;
      })
      .then((data) => {
        if (controller.signal.aborted || destroyed || targetKey !== reqKey) {
          return;
        }
        const fresh = mergeFreshKeys(currentTarget.hit.keys, data.keys);
        loadedState = {
          key: reqKey,
          extra: fresh,
          total: data.total,
          exhausted: data.keys.length === 0 || fresh.length === 0,
          loading: false,
          error: false,
        };
      })
      .catch(() => {
        if (controller.signal.aborted || destroyed || targetKey !== reqKey) {
          return;
        }
        loadedState = {
          key: reqKey,
          extra: [],
          total: null,
          exhausted: false,
          loading: false,
          error: true,
        };
      })
      .finally(() => {
        if (activeController === controller) {
          activeController = null;
        }
      });
    return () => {
      if (activeController === controller) {
        activeController = null;
      }
      controller.abort();
    };
  };

  const syncDialogModal: Attachment<HTMLDialogElement> = (dialog) => {
    if (target !== null) {
      if (!dialog.open) {
        dialog.showModal();
        if (scrollContainer !== null) {
          scrollContainer.scrollTop = 0;
        }
      }
    } else if (dialog.open) {
      dialog.close();
    }
  };

  function isPointOutsideRect(clientX: number, clientY: number, rect: DOMRect): boolean {
    return (
      clientX < rect.left || clientX > rect.right || clientY < rect.top || clientY > rect.bottom
    );
  }

  function handleDialogClose(event: Event & { currentTarget: HTMLDialogElement }): void {
    event.currentTarget.returnValue = "";
    abortActiveFetch();
    loadedState = null;
    copiedId = null;
    if (copyTimer !== null) {
      clearTimeout(copyTimer);
      copyTimer = null;
    }
    if (target !== null) {
      onClose();
    }
  }

  function handleBackdropPointerDown(
    event: PointerEvent & { currentTarget: HTMLDialogElement },
  ): void {
    if ("closedBy" in HTMLDialogElement.prototype) {
      pointerDownOutside = false;
      return;
    }
    const dialog = event.currentTarget;
    pointerDownOutside =
      event.target === dialog &&
      isPointOutsideRect(event.clientX, event.clientY, dialog.getBoundingClientRect());
  }

  function handleBackdropPointerUp(
    event: PointerEvent & { currentTarget: HTMLDialogElement },
  ): void {
    if (!pointerDownOutside || "closedBy" in HTMLDialogElement.prototype) {
      pointerDownOutside = false;
      return;
    }
    const dialog = event.currentTarget;
    const outside =
      event.target === dialog &&
      isPointOutsideRect(event.clientX, event.clientY, dialog.getBoundingClientRect());
    pointerDownOutside = false;
    if (outside && dialog.open) {
      dialog.close();
    }
  }
</script>

<dialog
  {@attach syncDialogModal}
  {@attach syncInitialFetch}
  aria-labelledby="doc-keys-drawer-title"
  closedby="any"
  onclose={handleDialogClose}
  onpointerdown={handleBackdropPointerDown}
  onpointerup={handleBackdropPointerUp}
  class="m-0 ml-auto h-dvh max-h-dvh w-full max-w-2xl flex-col overflow-hidden border-l border-border bg-card p-0 text-foreground open:flex"
>
  <span class="sr-only" role="status" aria-live="polite">
    {copiedId !== null ? t.search.results.copiedKey : ""}
  </span>

  <div
    class="flex flex-wrap items-start justify-between gap-2 border-b border-border px-4 py-3 sm:gap-3 sm:px-5 sm:py-4"
  >
    <div class="flex min-w-0 flex-1 flex-col gap-1 sm:gap-1.5">
      <h2 id="doc-keys-drawer-title" class="text-sm font-semibold tracking-tight sm:text-base">
        {t.search.keysDrawer.title}
      </h2>

      {#if target !== null}
        <div class="flex flex-wrap items-center gap-1 sm:gap-1.5">
          <Badge variant="secondary" class="font-mono" lang="en">{target.hit.text_source}</Badge>
          <Badge variant="outline" class="font-mono" lang="en">{target.hit.locale}</Badge>
          {#if target.state.channel === "BETA"}
            <span
              lang={uiLang === "en" ? "en" : undefined}
              class={uiLang === "en"
                ? "inline-flex items-center rounded-full border border-beta-channel-border bg-beta-channel px-2 py-0.5 font-mono text-xs font-medium text-beta-channel-foreground"
                : "inline-flex items-center rounded-full border border-beta-channel-border bg-beta-channel px-2 py-0.5 text-xs font-medium text-beta-channel-foreground"}
            >
              {t.channels.BETA}
            </span>
          {:else if uiLang === "en"}
            <Badge variant="default" class="font-mono" lang="en">{t.channels.REL}</Badge>
          {:else}
            <Badge variant="default">{t.channels.REL}</Badge>
          {/if}

          {#if target.hit.change?.kind === "added"}
            <span
              class="inline-flex items-center rounded-full border border-diff-add-border bg-diff-add px-2 py-0.5 text-xs font-medium text-diff-add-foreground"
            >
              {t.search.results.changeAdded}
            </span>
          {:else if target.hit.change?.kind === "modified"}
            <span
              class="inline-flex items-center rounded-full border border-diff-mod-border bg-diff-mod px-2 py-0.5 text-xs font-medium text-diff-mod-foreground"
            >
              {t.search.results.changeModified}
            </span>
          {/if}

          <Badge variant="outline" class="font-mono" title={t.search.results.firstSeenTooltip}>
            {formatMessage(t.search.results.firstSeen, { version: target.hit.value_first_seen })}
          </Badge>
        </div>

        {#if readableTitle}
          <p
            lang={primaryLang}
            title={readableTitle}
            class="truncate text-xs font-semibold text-foreground"
          >
            {readableTitle}
          </p>
        {/if}

        {#if textPreview}
          <p
            lang={primaryLang}
            class="line-clamp-1 text-xs leading-relaxed text-muted-foreground sm:line-clamp-2"
          >
            {textPreview}
          </p>
        {/if}

        <span class="pt-0.5 font-mono text-xs text-muted-foreground">
          {#if windowSummary?.isTruncatedByCap && !windowSummary.isCapReached}
            {formatMessage(t.search.keysDrawer.countSummaryCapped, {
              shown: numberFormatter.format(allKeys.length),
              total: numberFormatter.format(totalKeys),
              cap: numberFormatter.format(windowSummary.browsableTotal),
            })}
          {:else}
            {formatMessage(t.search.keysDrawer.countSummary, {
              shown: numberFormatter.format(allKeys.length),
              total: numberFormatter.format(totalKeys),
            })}
          {/if}
        </span>
      {/if}
    </div>

    <form method="dialog" class="shrink-0">
      <Button
        type="submit"
        variant="ghost"
        size="icon"
        class="size-11 sm:size-8"
        aria-label={t.search.keysDrawer.close}
        title={t.search.keysDrawer.close}
      >
        <X class="size-4" aria-hidden="true" />
      </Button>
    </form>
  </div>

  <div
    bind:this={scrollContainer}
    class="min-h-0 flex-1 [scrollbar-gutter:stable] overflow-y-auto px-5 py-4"
  >
    {#if target !== null}
      <div class="flex flex-col gap-3">
        <ul class="flex flex-col gap-2">
          {#each allKeys as keyItem, idx (keyItem.text_key)}
            <KeyRow
              {keyItem}
              channel={target.state.channel}
              locale={target.hit.locale}
              valueFirstSeen={target.hit.value_first_seen}
              {primaryLang}
              duplicateNodeKeys={allDuplicateNodeKeys}
              secondaryLocale={target.state.secondary_locale}
              {copiedId}
              onCopy={(id, value) => void copyToClipboard(id, value)}
              onOpenHistory={handleOpenKeyHistory}
              deferred={idx >= DOC_KEYS_DEFER_AFTER_INDEX}
            />
          {/each}
        </ul>

        {#if isError}
          <div
            role="alert"
            class="flex items-center justify-between gap-3 rounded-lg border border-diff-del-border bg-diff-del px-3.5 py-2.5 text-xs text-diff-del-foreground"
          >
            <div class="flex min-w-0 items-center gap-2">
              <CircleX class="size-4 shrink-0" aria-hidden="true" />
              <span class="min-w-0">{t.search.keysDrawer.error}</span>
            </div>
            <Button type="button" variant="outline" size="xs" onclick={() => void fetchNextBatch()}>
              <RotateCw class="size-3" aria-hidden="true" />
              <span>{t.controls.retry}</span>
            </Button>
          </div>
        {:else if isInitialLoading}
          <div class="flex items-center gap-2 py-2 text-xs text-muted-foreground">
            <LoaderCircle class="size-3.5 animate-spin" aria-hidden="true" />
            <span>{t.search.keysDrawer.loading}</span>
          </div>
        {:else if canLoadMore}
          <div>
            <Button
              variant="outline"
              size="sm"
              class="min-h-11 w-full sm:min-h-9 sm:w-auto"
              disabled={isLoading}
              onclick={() => void fetchNextBatch()}
            >
              {#if isLoading}
                <LoaderCircle class="size-3.5 animate-spin" aria-hidden="true" />
                <span>{t.search.keysDrawer.loading}</span>
              {:else}
                <span>{loadMoreLabel}</span>
              {/if}
            </Button>
          </div>
        {:else if windowSummary?.isCapReached}
          <p
            class="rounded-lg border border-border-subtle bg-surface-subtle px-3.5 py-2.5 text-xs leading-relaxed text-muted-foreground"
          >
            {formatMessage(t.search.keysDrawer.capReachedNotice, {
              cap: numberFormatter.format(windowSummary.browsableTotal),
              total: numberFormatter.format(totalKeys),
            })}
          </p>
        {/if}
      </div>
    {/if}
  </div>
</dialog>
