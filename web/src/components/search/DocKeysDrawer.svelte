<script lang="ts" module>
  import type { SearchHit, TextSearchQueryState } from "@/generated/types";

  export interface DocKeysTarget {
    readonly hit: SearchHit;
    readonly state: TextSearchQueryState;
  }
</script>

<script lang="ts">
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import { onDestroy, untrack } from "svelte";
  import type { Attachment } from "svelte/attachments";

  import {
    changeBadge,
    drawerCloseBtn,
    sourceBadges,
    type HistoryTarget,
  } from "@/components/search/KeyHistoryDrawer.svelte";
  import KeyRow from "@/components/search/KeyRow.svelte";
  import { DrawerDialog, ErrorAlert } from "@/components/shared";
  import { Badge } from "@/components/ui/badge";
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

  interface LoadedState {
    readonly key: string;
    readonly extra: readonly HydratedKey[];
    readonly total: number | null;
    readonly exhausted: boolean;
    readonly status: "idle" | "loading" | "error";
  }

  let p: Props = $props();
  let loaded = $state.raw<LoadedState | null>(null);
  let controller: AbortController | null = null;
  let destroyed = false;
  const clipboard = new ClipboardCopy();

  const d = $derived(i18n.t.search.keysDrawer);
  const r = $derived(i18n.t.search.results);
  const hasDlg = $derived(p.hasChannelDialogue ?? true);
  const targetKey = $derived(
    p.target === null
      ? null
      : buildDocKeysHelperUrl(p.target.hit, p.target.state, p.shortSha, 0, 1, hasDlg),
  );
  const active = $derived(targetKey !== null && loaded?.key === targetKey ? loaded : null);
  const allKeys = $derived<readonly HydratedKey[]>(
    p.target === null ? [] : [...p.target.hit.keys, ...(active?.extra ?? [])],
  );
  const duplicateNodeKeys = $derived(
    buildDuplicateNodeRefKeys(allKeys.flatMap((k) => k.dialogue_refs ?? [])),
  );
  const totalKeys = $derived(
    p.target === null ? 0 : (active?.total ?? p.target.hit.total_key_count),
  );
  const getWin = (shown: number, total: number) =>
    p.target === null
      ? null
      : computeDocKeysWindow(shown, p.target.hit.keys.length, total, p.maxDocKeysOffset);
  const initWin = $derived(
    p.target === null ? null : getWin(p.target.hit.keys.length, p.target.hit.total_key_count),
  );
  const win = $derived(getWin(allKeys.length, totalKeys));
  const isInitLoading = $derived(
    p.target !== null && active === null && (initWin?.nextBatchSize ?? 0) > 0,
  );
  const isLoading = $derived(isInitLoading || active?.status === "loading");
  const isError = $derived(active?.status === "error");
  const canLoadMore = $derived(
    win !== null && win.nextBatchSize > 0 && !(active?.exhausted ?? false),
  );
  const primaryLang = $derived<"zh-Hans" | "en">(p.target?.hit.locale === "CHS" ? "zh-Hans" : "en");
  const readableTitle = $derived(p.target?.hit.keys[0]?.readable_title ?? null);
  const textPreview = $derived(
    p.target === null ? "" : p.target.hit.text.slice(0, 320).replace(/\s+/g, " ").trim(),
  );

  const loadMoreLabel = $derived.by(() => {
    if (win === null || win.nextBatchSize <= 0) return "";
    const vars = {
      count: i18n.num(win.nextBatchSize),
      remaining: i18n.num(win.browsableRemaining),
      cap: i18n.num(win.browsableTotal),
    };
    const isFinal = win.nextBatchSize >= win.browsableRemaining;
    if (win.isTruncatedByCap)
      return i18n.fmt(isFinal ? d.loadMoreFinalCapped : d.loadMoreCapped, vars);
    if (!isFinal) return i18n.fmt(d.loadMore, vars);
    return win.nextBatchSize === 1 ? d.loadMoreFinalSingle : i18n.fmt(d.loadMoreFinal, vars);
  });

  const abortFetch = () => {
    controller?.abort();
    controller = null;
  };
  onDestroy(() => {
    destroyed = true;
    clipboard.dispose();
    abortFetch();
  });

  async function fetchBatch(isInitial: boolean): Promise<void> {
    const cur = p.target;
    const key = targetKey;
    const w = isInitial ? initWin : win;
    if (cur === null || key === null || w === null || w.nextBatchSize <= 0) return;
    if (!isInitial && (isLoading || (active?.exhausted ?? false))) return;
    const baseExtra = isInitial ? [] : (active?.extra ?? []);
    const baseTotal = isInitial ? null : (active?.total ?? null);
    const set = (patch: Partial<LoadedState>) => {
      loaded = {
        key,
        extra: baseExtra,
        total: baseTotal,
        exhausted: false,
        status: "idle",
        ...patch,
      };
    };
    abortFetch();
    const ac = (controller = new AbortController());
    if (!isInitial) set({ status: "loading" });
    try {
      const url = buildDocKeysHelperUrl(
        cur.hit,
        cur.state,
        p.shortSha,
        cur.hit.keys.length + baseExtra.length,
        w.nextBatchSize,
        hasDlg,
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
      if (!ac.signal.aborted && !destroyed && targetKey === key) set({ status: "error" });
    } finally {
      if (controller === ac) controller = null;
    }
  }

  const syncInitialFetch: Attachment<HTMLDivElement> = (el) => {
    if (p.target !== null) el.scrollTop = 0;
    if (targetKey !== null && (initWin?.nextBatchSize ?? 0) > 0)
      void untrack(() => fetchBatch(true));
    return abortFetch;
  };

  function handleClose(): void {
    abortFetch();
    loaded = null;
    clipboard.reset();
    if (p.target !== null) p.onClose();
  }
</script>

<DrawerDialog
  open={p.target !== null}
  onClose={handleClose}
  ariaLabelledBy="doc-keys-drawer-title"
  class="max-w-2xl"
>
  <span class="sr-only" role="status" aria-live="polite">
    {clipboard.copiedId !== null ? r.copiedKey : ""}
  </span>

  <div class="ui-drawer-hdr gap-2 px-4 py-3 sm:gap-3 sm:px-5 sm:py-4">
    <div class="flex min-w-0 flex-1 flex-col gap-1 sm:gap-1.5">
      <h2 id="doc-keys-drawer-title" class="text-sm font-semibold tracking-tight sm:text-base">
        {d.title}
      </h2>
      {#if p.target !== null}
        <div class="flex flex-wrap items-center gap-1 sm:gap-1.5">
          {@render sourceBadges(
            p.target.hit.text_source,
            p.target.hit.locale,
            p.target.state.channel,
          )}
          {@render changeBadge(p.target.hit.change?.kind)}
          <Badge variant="outline" class="font-mono" title={r.firstSeenTooltip}>
            {i18n.fmt(r.firstSeen, { version: p.target.hit.value_first_seen })}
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
        <span class="ui-meta pt-0.5">
          {i18n.fmt(
            win?.isTruncatedByCap && !win.isCapReached ? d.countSummaryCapped : d.countSummary,
            {
              shown: i18n.num(allKeys.length),
              total: i18n.num(totalKeys),
              cap: i18n.num(win?.browsableTotal ?? totalKeys),
            },
          )}
        </span>
      {/if}
    </div>
    {@render drawerCloseBtn(d.close, "size-11 sm:size-8")}
  </div>

  <div {@attach syncInitialFetch} class="ui-drawer-body">
    {#if p.target !== null}
      {const tgt = $derived(p.target)}
      <div class="flex flex-col gap-3">
        <ul class="flex flex-col gap-2">
          {#each allKeys as keyItem, idx (keyItem.text_key)}
            <KeyRow
              {keyItem}
              channel={tgt.state.channel}
              locale={tgt.hit.locale}
              valueFirstSeen={tgt.hit.value_first_seen}
              {primaryLang}
              {duplicateNodeKeys}
              secondaryLocale={tgt.state.secondary_locale}
              copiedId={clipboard.copiedId}
              onCopy={(id, value) => void clipboard.copy(id, value)}
              onOpenHistory={(textKey) =>
                p.onOpenHistory({
                  textKey,
                  textSource: tgt.hit.text_source,
                  locale: tgt.hit.locale,
                  secondaryLocale: tgt.state.secondary_locale,
                  channel: tgt.state.channel,
                })}
              deferred={idx >= DOC_KEYS_DEFER_AFTER_INDEX}
            />
          {/each}
        </ul>

        {#if isError}
          <ErrorAlert compact message={d.error} onRetry={() => void fetchBatch(false)} />
        {:else if isInitLoading}
          <div class="flex items-center gap-2 py-2 text-xs text-muted-foreground">
            <LoaderCircle class="size-3.5 animate-spin" aria-hidden="true" /><span>
              {d.loading}
            </span>
          </div>
        {:else if canLoadMore}
          <div>
            <button
              type="button"
              disabled={isLoading}
              onclick={() => void fetchBatch(false)}
              class="ui-btn h-auto min-h-11 w-full sm:min-h-9 sm:w-auto"
            >
              {#if isLoading}<LoaderCircle class="size-3.5 animate-spin" aria-hidden="true" /><span>
                  {d.loading}
                </span>{:else}<span>{loadMoreLabel}</span>{/if}
            </button>
          </div>
        {:else if win?.isCapReached}
          <p class="ui-panel-subtle px-3.5 py-2.5 text-xs leading-relaxed text-muted-foreground">
            {i18n.fmt(d.capReachedNotice, {
              cap: i18n.num(win.browsableTotal),
              total: i18n.num(totalKeys),
            })}
          </p>
        {/if}
      </div>
    {/if}
  </div>
</DrawerDialog>
