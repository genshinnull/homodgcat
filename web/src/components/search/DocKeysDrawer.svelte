<script lang="ts" module>
  import type { SearchHit, TextSearchQueryState } from "@/generated/types";

  export interface DocKeysTarget {
    readonly hit: SearchHit;
    readonly state: TextSearchQueryState;
  }
</script>

<script lang="ts">
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import X from "@lucide/svelte/icons/x";
  import { onDestroy, untrack } from "svelte";
  import type { Attachment } from "svelte/attachments";

  import { channelBadge, type HistoryTarget } from "@/components/search/KeyHistoryDrawer.svelte";
  import KeyRow from "@/components/search/KeyRow.svelte";
  import { DrawerDialog, ErrorAlert, StatusBadge } from "@/components/shared";
  import { Badge } from "@/components/ui/badge";
  import { Button } from "@/components/ui/button";
  import type { DocKeysResponse, HydratedKey } from "@/generated/types";
  import { buildDuplicateNodeRefKeys } from "@/lib/dialogue-url.ts";
  import { computeDocKeysWindow, DOC_KEYS_DEFER_AFTER_INDEX } from "@/lib/doc-keys.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import { buildDocKeysHelperUrl } from "@/lib/search-url.ts";
  import { ClipboardCopy } from "@/lib/ui.svelte.ts";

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
  let activeController: AbortController | null = null;
  let destroyed = false;
  const clipboard = new ClipboardCopy();

  const d = $derived(i18n.t.search.keysDrawer);
  const r = $derived(i18n.t.search.results);
  const targetKey = $derived(
    target === null
      ? null
      : buildDocKeysHelperUrl(target.hit, target.state, shortSha, 0, 1, hasChannelDialogue),
  );
  const activeLoaded = $derived(
    targetKey !== null && loadedState?.key === targetKey ? loadedState : null,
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
  const getWindow = (shown: number, total: number) =>
    target === null
      ? null
      : computeDocKeysWindow(shown, target.hit.keys.length, total, maxDocKeysOffset);
  const initialWindow = $derived(
    target === null ? null : getWindow(target.hit.keys.length, target.hit.total_key_count),
  );
  const windowSummary = $derived(getWindow(allKeys.length, totalKeys));
  const isInitialLoading = $derived(
    target !== null && activeLoaded === null && (initialWindow?.nextBatchSize ?? 0) > 0,
  );
  const isLoading = $derived(isInitialLoading || (activeLoaded?.loading ?? false));
  const isError = $derived(activeLoaded?.error ?? false);
  const canLoadMore = $derived(
    windowSummary !== null &&
      windowSummary.nextBatchSize > 0 &&
      !(activeLoaded?.exhausted ?? false),
  );
  const primaryLang = $derived<"zh-Hans" | "en">(target?.hit.locale === "CHS" ? "zh-Hans" : "en");
  const readableTitle = $derived(target?.hit.keys[0]?.readable_title ?? null);
  const textPreview = $derived(
    target === null ? "" : target.hit.text.slice(0, 320).replace(/\s+/g, " ").trim(),
  );
  const loadMoreLabel = $derived.by(() => {
    if (windowSummary === null || windowSummary.nextBatchSize <= 0) return "";
    const count = i18n.num(windowSummary.nextBatchSize);
    const remaining = i18n.num(windowSummary.browsableRemaining);
    const isFinal = windowSummary.nextBatchSize >= windowSummary.browsableRemaining;
    if (windowSummary.isTruncatedByCap) {
      return i18n.fmt(isFinal ? d.loadMoreFinalCapped : d.loadMoreCapped, {
        count,
        remaining,
        cap: i18n.num(windowSummary.browsableTotal),
      });
    }
    return isFinal
      ? windowSummary.nextBatchSize === 1
        ? d.loadMoreFinalSingle
        : i18n.fmt(d.loadMoreFinal, { count })
      : i18n.fmt(d.loadMore, { count, remaining });
  });

  function abortActiveFetch(): void {
    activeController?.abort();
    activeController = null;
  }

  onDestroy(() => {
    destroyed = true;
    clipboard.dispose();
    abortActiveFetch();
  });

  async function fetchBatch(isInitial: boolean): Promise<void> {
    const cur = target;
    const key = targetKey;
    const win = isInitial ? initialWindow : windowSummary;
    if (cur === null || key === null || win === null || win.nextBatchSize <= 0) return;
    if (!isInitial && (isLoading || (activeLoaded?.exhausted ?? false))) return;
    const baseExtra = isInitial ? [] : (activeLoaded?.extra ?? []);
    const baseTotal = isInitial ? null : (activeLoaded?.total ?? null);
    const set = (patch: Partial<LoadedKeysState>) => {
      loadedState = {
        key,
        extra: baseExtra,
        total: baseTotal,
        exhausted: false,
        loading: false,
        error: false,
        ...patch,
      };
    };

    abortActiveFetch();
    const ac = new AbortController();
    activeController = ac;
    if (!isInitial) set({ loading: true });

    try {
      const url = buildDocKeysHelperUrl(
        cur.hit,
        cur.state,
        shortSha,
        cur.hit.keys.length + baseExtra.length,
        win.nextBatchSize,
        hasChannelDialogue,
      );
      const res = await fetch(url, { headers: { Accept: "application/json" }, signal: ac.signal });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = (await res.json()) as DocKeysResponse;
      if (ac.signal.aborted || destroyed || targetKey !== key) return;
      const seen = new Set([...cur.hit.keys, ...baseExtra].map((k) => k.text_key));
      const fresh = data.keys.filter((k) => !seen.has(k.text_key));
      set({
        extra: fresh.length > 0 ? [...baseExtra, ...fresh] : baseExtra,
        total: data.total,
        exhausted: data.keys.length === 0 || fresh.length === 0,
      });
    } catch {
      if (!ac.signal.aborted && !destroyed && targetKey === key) set({ error: true });
    } finally {
      if (activeController === ac) activeController = null;
    }
  }

  const syncInitialFetch: Attachment<HTMLDivElement> = (el) => {
    if (target !== null) el.scrollTop = 0;
    if (targetKey !== null && (initialWindow?.nextBatchSize ?? 0) > 0) {
      void untrack(() => fetchBatch(true));
    }
    return abortActiveFetch;
  };

  function handleClose(): void {
    abortActiveFetch();
    loadedState = null;
    clipboard.reset();
    if (target !== null) onClose();
  }
</script>

<DrawerDialog
  open={target !== null}
  onClose={handleClose}
  ariaLabelledBy="doc-keys-drawer-title"
  class="max-w-2xl"
>
  <span class="sr-only" role="status" aria-live="polite">
    {clipboard.copiedId !== null ? r.copiedKey : ""}
  </span>

  <div
    class="flex flex-wrap items-start justify-between gap-2 border-b border-border px-4 py-3 sm:gap-3 sm:px-5 sm:py-4"
  >
    <div class="flex min-w-0 flex-1 flex-col gap-1 sm:gap-1.5">
      <h2 id="doc-keys-drawer-title" class="text-sm font-semibold tracking-tight sm:text-base">
        {d.title}
      </h2>

      {#if target !== null}
        <div class="flex flex-wrap items-center gap-1 sm:gap-1.5">
          <Badge variant="secondary" class="font-mono" lang="en">{target.hit.text_source}</Badge>
          <Badge variant="outline" class="font-mono" lang="en">{target.hit.locale}</Badge>
          {@render channelBadge(target.state.channel)}
          {#if target.hit.change?.kind === "added" || target.hit.change?.kind === "modified"}
            <StatusBadge
              tone={target.hit.change.kind === "added" ? "add" : "mod"}
              class="py-0.5 text-xs"
            >
              {target.hit.change.kind === "added" ? r.changeAdded : r.changeModified}
            </StatusBadge>
          {/if}
          <Badge variant="outline" class="font-mono" title={r.firstSeenTooltip}>
            {i18n.fmt(r.firstSeen, { version: target.hit.value_first_seen })}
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
          {i18n.fmt(
            windowSummary?.isTruncatedByCap && !windowSummary.isCapReached
              ? d.countSummaryCapped
              : d.countSummary,
            {
              shown: i18n.num(allKeys.length),
              total: i18n.num(totalKeys),
              cap: i18n.num(windowSummary?.browsableTotal ?? totalKeys),
            },
          )}
        </span>
      {/if}
    </div>

    <form method="dialog" class="shrink-0">
      <Button
        type="submit"
        variant="ghost"
        size="icon"
        class="size-11 sm:size-8"
        aria-label={d.close}
        title={d.close}
      >
        <X class="size-4" aria-hidden="true" />
      </Button>
    </form>
  </div>

  <div
    {@attach syncInitialFetch}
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
              copiedId={clipboard.copiedId}
              onCopy={(id, value) => void clipboard.copy(id, value)}
              onOpenHistory={(textKey) =>
                onOpenHistory({
                  textKey,
                  textSource: target.hit.text_source,
                  locale: target.hit.locale,
                  secondaryLocale: target.state.secondary_locale,
                  channel: target.state.channel,
                })}
              deferred={idx >= DOC_KEYS_DEFER_AFTER_INDEX}
            />
          {/each}
        </ul>

        {#if isError}
          <ErrorAlert compact message={d.error} onRetry={() => void fetchBatch(false)} />
        {:else if isInitialLoading}
          <div class="flex items-center gap-2 py-2 text-xs text-muted-foreground">
            <LoaderCircle class="size-3.5 animate-spin" aria-hidden="true" />
            <span>{d.loading}</span>
          </div>
        {:else if canLoadMore}
          <div>
            <Button
              variant="outline"
              size="sm"
              class="min-h-11 w-full sm:min-h-9 sm:w-auto"
              disabled={isLoading}
              onclick={() => void fetchBatch(false)}
            >
              {#if isLoading}
                <LoaderCircle class="size-3.5 animate-spin" aria-hidden="true" />
                <span>{d.loading}</span>
              {:else}
                <span>{loadMoreLabel}</span>
              {/if}
            </Button>
          </div>
        {:else if windowSummary?.isCapReached}
          <p
            class="rounded-lg border border-border-subtle bg-surface-subtle px-3.5 py-2.5 text-xs leading-relaxed text-muted-foreground"
          >
            {i18n.fmt(d.capReachedNotice, {
              cap: i18n.num(windowSummary.browsableTotal),
              total: i18n.num(totalKeys),
            })}
          </p>
        {/if}
      </div>
    {/if}
  </div>
</DrawerDialog>
