<script lang="ts">
  import ArrowDown from "@lucide/svelte/icons/arrow-down";
  import ArrowUp from "@lucide/svelte/icons/arrow-up";
  import CircleX from "@lucide/svelte/icons/circle-x";
  import Crosshair from "@lucide/svelte/icons/crosshair";
  import LayoutList from "@lucide/svelte/icons/layout-list";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import Maximize2 from "@lucide/svelte/icons/maximize-2";
  import MessageSquareText from "@lucide/svelte/icons/message-square-text";
  import Minimize2 from "@lucide/svelte/icons/minimize-2";
  import RotateCw from "@lucide/svelte/icons/rotate-cw";
  import Search from "@lucide/svelte/icons/search";
  import X from "@lucide/svelte/icons/x";
  import { onDestroy, untrack } from "svelte";
  import type { Attachment } from "svelte/attachments";

  import { AppLink, ErrorAlert, SegmentedToggle } from "@/components/shared";
  import { Button } from "@/components/ui/button";
  import type { ExcelFileMeta, ExcelFileQueryState } from "@/generated/types";
  import {
    fetchExcelAnnotations,
    fetchExcelContent,
    getCachedExcelAnnotations,
    getCachedExcelContent,
    lookupAnnotationAtLine,
    type ExcelContentCacheEntry,
    type ExcelLocaleAnnotations,
  } from "@/lib/excel-client-cache.ts";
  import { valueColorClass } from "@/lib/excel-format.ts";
  import {
    buildDisplayProjection,
    findDisplayRowForLine,
    getExcelLine,
    getLineMatchSpans,
    resolveRecordStartLine,
    searchExcelJson,
    type ExcelDisplayProjection,
    type ExcelJsonFilterMode,
    type ExcelJsonSearchResult,
  } from "@/lib/excel-json-index.ts";
  import {
    parseCanonicalJsonLine,
    shouldInlineAnnotation,
    splitTokenWithHighlights,
    type LineMatchSpan,
  } from "@/lib/excel-json.ts";
  import { buildExcelFileUrl, parseJumpInput } from "@/lib/excel-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import { replaceInertiaUrlState } from "@/lib/inertia-history.ts";
  import type { Locale } from "@/lib/search-url.ts";
  import { createFetchAttachment } from "@/lib/ui.svelte.ts";
  import { cn } from "@/lib/utils.ts";
  import { RowMeasureBatch, VirtualHeightModel } from "@/lib/virtual-list.ts";

  interface Props {
    filename: string;
    shortSha: string;
    state: ExcelFileQueryState;
    meta: ExcelFileMeta;
    error: string | null;
    historyOpen?: boolean;
    onOpenHistory: (textKey: string) => void;
    onHighlightLineChange?: (line: number | null) => void;
    onSearchStateChange?: (q: string, cs: boolean, regex: boolean) => void;
    onExpandedChange?: (expanded: boolean) => void;
  }

  interface ResolvedLineAnnotation {
    readonly key: string;
    readonly text: string | null;
    readonly secondaryText: string | null;
  }

  type ScrollAlign = "start" | "center" | "nearest";

  const DEFAULT_ROW_HEIGHT = 20;
  const INLINE_ANN_ROW_HEIGHT = 24;
  const GAP_ROW_HEIGHT = 28;
  const OVERSCAN = 18;
  const SEARCH_DEBOUNCE_MS = 110;
  const URL_SYNC_DEBOUNCE_MS = 180;

  let {
    filename,
    shortSha,
    state: queryState,
    meta,
    error,
    historyOpen = false,
    onOpenHistory,
    onHighlightLineChange,
    onSearchStateChange,
    onExpandedChange,
  }: Props = $props();

  const f = $derived(i18n.t.excel.file);
  const primaryLang = $derived(meta.locale === "CHS" ? "zh-Hans" : "en");
  const secondaryLocale = $derived(meta.secondary_locale ?? queryState.secondary_locale ?? null);
  const secondaryLang = $derived(secondaryLocale === "CHS" ? "zh-Hans" : "en");
  const hasSecondary = $derived(secondaryLocale !== null);
  const hasHashes = $derived((meta.hash_count ?? 0) > 0);
  const contentKey = $derived(`${shortSha}:${queryState.channel}:${filename}`);
  const primaryAnnKey = $derived(hasHashes ? `${contentKey}:${queryState.locale}` : null);
  const secondaryAnnKey = $derived(
    hasHashes && secondaryLocale !== null ? `${contentKey}:${secondaryLocale}` : null,
  );

  let loadedContent = $state.raw<ExcelContentCacheEntry | null>(null);
  let loadedAnns = $state.raw<Record<"primary" | "secondary", ExcelLocaleAnnotations | null>>({
    primary: null,
    secondary: null,
  });
  let errKeys = $state<Record<"content" | "primary" | "secondary", string | null>>({
    content: null,
    primary: null,
    secondary: null,
  });
  let retryCounter = $state(0);

  let showAnnotations = $state(true);
  let isExpanded = $derived.by(() => (void contentKey, false));
  let findInput = $derived.by(() => (void contentKey, queryState.q));
  let committedQuery = $derived.by(() => (void contentKey, queryState.q));
  let caseSensitive = $derived.by(() => (void contentKey, queryState.cs));
  let useRegex = $derived.by(() => (void contentKey, queryState.regex));
  let filterMode = $derived.by<ExcelJsonFilterMode>(() => (void contentKey, "all"));
  let activeMatchIdx = $derived.by(() => (void contentKey, -1));
  let highlightLine = $derived.by<number | null>(() => (void contentKey, queryState.line));
  let activeRecordId = $derived.by<string | null>(() => (void contentKey, queryState.record));
  let jumpInput = $derived.by(() => {
    void contentKey;
    return queryState.record !== null
      ? `#${queryState.record}`
      : queryState.line !== null
        ? `L${queryState.line}`
        : "";
  });
  let clientError = $derived.by<string | null>(() => (void contentKey, null));

  let scrollTop = $state(0);
  let viewportHeight = $state(520);
  let viewportWidth = $state(960);
  let heightRevision = $state(0);
  let scrollRequestSeq = $state(0);

  let viewportEl: HTMLDivElement | null = null;
  let findInputEl: HTMLInputElement | null = null;
  let expandButtonEl: HTMLButtonElement | null = null;
  let pendingRowScrollIndex: number | null = null;
  let pendingScrollAlign: ScrollAlign = "center";
  let savedAnchorRowIndex: number | null = null;
  let prevHeightModel: VirtualHeightModel | null = null;
  let prevProjection: ExcelDisplayProjection | null = null;
  let initialTargetHandledKey: string | null = null;
  let pendingRecordRetryAfterAnn = false;
  let lastCompositionEndAt: number | null = null;
  let searchDebounceTimer: ReturnType<typeof setTimeout> | null = null;
  let urlSyncTimer: ReturnType<typeof setTimeout> | null = null;
  let measureRafId: number | null = null;
  const measureBatch = new RowMeasureBatch();
  let rowObserver: ResizeObserver | null = null;

  const activeContent = $derived(
    loadedContent?.key === contentKey
      ? loadedContent
      : getCachedExcelContent(shortSha, queryState.channel, filename),
  );
  const resolveAnn = (
    slot: "primary" | "secondary",
    key: string | null,
    loc: Locale | null,
  ): ExcelLocaleAnnotations | null =>
    key === null || loc === null
      ? null
      : loadedAnns[slot]?.key === key
        ? loadedAnns[slot]
        : getCachedExcelAnnotations(shortSha, queryState.channel, filename, loc);

  const activePrimaryAnn = $derived(resolveAnn("primary", primaryAnnKey, queryState.locale));
  const activeSecondaryAnn = $derived(resolveAnn("secondary", secondaryAnnKey, secondaryLocale));
  const isContentError = $derived(activeContent === null && errKeys.content === contentKey);
  const isContentLoading = $derived(activeContent === null && !isContentError);
  const isAnnPending = (
    key: string | null,
    val: ExcelLocaleAnnotations | null,
    err: string | null,
  ): boolean => hasHashes && showAnnotations && key !== null && val === null && err !== key;
  const isSecondaryAnnLoading = $derived(
    isAnnPending(secondaryAnnKey, activeSecondaryAnn, errKeys.secondary),
  );
  const isAnnLoading = $derived(
    isAnnPending(primaryAnnKey, activePrimaryAnn, errKeys.primary) || isSecondaryAnnLoading,
  );
  const isAnnError = $derived(
    hasHashes &&
      showAnnotations &&
      ((primaryAnnKey !== null && errKeys.primary === primaryAnnKey) ||
        (secondaryAnnKey !== null && errKeys.secondary === secondaryAnnKey)),
  );

  const searchResult = $derived<ExcelJsonSearchResult | null>(
    activeContent !== null && committedQuery.length > 0
      ? searchExcelJson(activeContent.index, committedQuery, { caseSensitive, regex: useRegex })
      : null,
  );
  const searchError = $derived(searchResult?.error ?? null);
  const isQueryActive = $derived(committedQuery.length > 0 && searchError === null);
  const hasSearchMatches = $derived(isQueryActive && (searchResult?.totalMatches ?? 0) > 0);
  const effectiveFilterMode = $derived<ExcelJsonFilterMode>(isQueryActive ? filterMode : "all");
  const projection = $derived<ExcelDisplayProjection>(
    activeContent === null
      ? { mode: "all", rowCount: 0, rows: null }
      : buildDisplayProjection(activeContent.index, searchResult, effectiveFilterMode),
  );

  const countLines = (text: string | null, cols: number): number =>
    text === null
      ? 1
      : text.split("\n").reduce((sum, seg) => sum + Math.max(1, Math.ceil(seg.length / cols)), 0);

  function resolveAnnotationForLine(lineNo: number): ResolvedLineAnnotation | null {
    if (!hasHashes || activePrimaryAnn === null) return null;
    const primary = lookupAnnotationAtLine(activePrimaryAnn, lineNo);
    if (primary === null) return null;
    const secondary =
      hasSecondary && activeSecondaryAnn !== null
        ? lookupAnnotationAtLine(activeSecondaryAnn, lineNo)
        : null;
    return { key: primary.key, text: primary.text, secondaryText: secondary?.text ?? null };
  }

  const heightModel = $derived.by<VirtualHeightModel>(() => {
    const count = projection.rowCount;
    const model = new VirtualHeightModel(count, DEFAULT_ROW_HEIGHT);
    if (count === 0) return model;
    const applyAnn = (rowIdx: number, lineNo: number): void => {
      const ann = resolveAnnotationForLine(lineNo);
      if (ann === null) return;
      const inline = shouldInlineAnnotation(ann.text, ann.secondaryText, hasSecondary);
      const pLines = countLines(ann.text, 56);
      const blockH = hasSecondary
        ? DEFAULT_ROW_HEIGHT +
          42 +
          Math.min(28, Math.max(pLines, countLines(ann.secondaryText, 44))) * 17
        : DEFAULT_ROW_HEIGHT + 22 + Math.min(28, pLines) * 17;
      model.setEstimatedHeight(rowIdx, inline ? INLINE_ANN_ROW_HEIGHT : blockH);
    };
    const rows = projection.rows;
    if (rows !== null) {
      for (let r = 0; r < count; r += 1) {
        const val = rows[r] ?? -1;
        if (val < 0) model.setEstimatedHeight(r, GAP_ROW_HEIGHT);
        else if (showAnnotations && activePrimaryAnn !== null) applyAnn(r, val + 1);
      }
    } else if (showAnnotations && activePrimaryAnn !== null) {
      for (const lineNo of activePrimaryAnn.lines) {
        if (lineNo >= 1 && lineNo <= count) applyAnn(lineNo - 1, lineNo);
      }
    }
    return model;
  });

  const viewportRange = $derived.by(
    () => (
      void heightRevision,
      heightModel.computeViewportRange(scrollTop, viewportHeight, OVERSCAN)
    ),
  );
  const visibleRowIndices = $derived<readonly number[]>(
    viewportRange.endIndex < viewportRange.startIndex
      ? []
      : Array.from(
          { length: viewportRange.endIndex - viewportRange.startIndex + 1 },
          (_, i) => viewportRange.startIndex + i,
        ),
  );
  const combinedError = $derived(clientError ?? error);
  const displayedTotalLines = $derived(activeContent?.index.lineCount ?? meta.total_lines);
  const matchCounterText = $derived.by(() => {
    if (!isQueryActive || searchResult === null) return "";
    if (searchResult.totalMatches === 0) return f.jsonNoMatches;
    return i18n.fmt(searchResult.matchesCapped ? f.jsonMatchCounterCapped : f.jsonMatchCounter, {
      current: i18n.num(activeMatchIdx >= 0 ? activeMatchIdx + 1 : 0),
      total: i18n.num(searchResult.totalMatches),
    });
  });
  const filterModeOptions = $derived(
    searchResult === null
      ? []
      : [
          { value: "all" as const, label: f.jsonModeAll },
          {
            value: "records" as const,
            label: i18n.count(f.jsonModeRecords, searchResult.matchedRecordCount),
          },
          {
            value: "lines" as const,
            label: i18n.count(f.jsonModeLines, searchResult.uniqueMatchedLines.length),
          },
        ],
  );

  onDestroy(() => {
    if (searchDebounceTimer !== null) clearTimeout(searchDebounceTimer);
    if (urlSyncTimer !== null) clearTimeout(urlSyncTimer);
    if (measureRafId !== null && typeof window !== "undefined") {
      window.cancelAnimationFrame(measureRafId);
    }
    rowObserver?.disconnect();
    rowObserver = null;
    measureBatch.clear();
  });

  const clearVirtualCache = (): void => {
    heightModel.clearMeasurements();
    measureBatch.clear();
  };

  function syncUrlNow(): void {
    if (urlSyncTimer !== null) clearTimeout(urlSyncTimer);
    urlSyncTimer = null;
    if (typeof window === "undefined") return;
    const statePatch = {
      q: committedQuery,
      cs: caseSensitive,
      regex: useRegex,
      line: activeRecordId === null ? highlightLine : null,
      record: activeRecordId,
    };
    const nextUrl = buildExcelFileUrl(filename, {
      channel: queryState.channel,
      locale: queryState.locale,
      secondaryLocale: queryState.secondary_locale,
      view: "json",
      ...statePatch,
    });
    replaceInertiaUrlState(nextUrl, { ...queryState, ...statePatch });
  }

  function scheduleUrlSync(): void {
    if (typeof window === "undefined") return;
    if (urlSyncTimer !== null) clearTimeout(urlSyncTimer);
    urlSyncTimer = setTimeout(() => {
      urlSyncTimer = null;
      syncUrlNow();
    }, URL_SYNC_DEBOUNCE_MS);
  }

  const findMatchIndexForLine = (res: ExcelJsonSearchResult, lineIdx0: number): number =>
    Math.max(
      0,
      res.matchLines.findIndex((ln) => ln >= lineIdx0),
    );

  function getCurrentVisibleLine0(): number {
    if (projection.rows === null) return viewportRange.visibleStart;
    for (let r = viewportRange.visibleStart; r < projection.rowCount; r += 1) {
      if ((projection.rows[r] ?? -1) >= 0) return projection.rows[r]!;
    }
    return 0;
  }

  const notifyHighlight = (nextLine: number | null): void => {
    highlightLine = nextLine;
    onHighlightLineChange?.(nextLine);
  };

  function applyRowScroll(
    node: HTMLDivElement,
    model: VirtualHeightModel,
    rowIdx: number,
    align: ScrollAlign,
  ): void {
    const vh = Math.max(1, node.clientHeight || viewportHeight);
    const target = model.computeScrollTopForRow(rowIdx, vh, align, node.scrollTop);
    node.scrollTop = target;
    scrollTop = target;
  }

  const queueScroll = (rowIndex: number, align: ScrollAlign = "center"): void => {
    pendingRowScrollIndex = rowIndex;
    pendingScrollAlign = align;
    scrollRequestSeq += 1;
  };

  function scrollToLine(
    lineNo: number,
    opts: { immediate?: boolean; align?: ScrollAlign; forceExitFilter?: boolean } = {},
  ): void {
    if (activeContent === null || activeContent.index.lineCount === 0) return;
    const align = opts.align ?? "center";
    const lineIdx0 = Math.max(0, Math.min(activeContent.index.lineCount - 1, lineNo - 1));
    const exitFilter = Boolean(opts.forceExitFilter) && filterMode !== "all";
    const rowIdx = exitFilter ? -1 : findDisplayRowForLine(projection, lineIdx0);
    if (rowIdx !== -1 && rowIdx < heightModel.count) {
      if (opts.immediate !== false && viewportEl !== null) {
        applyRowScroll(viewportEl, heightModel, rowIdx, align);
        pendingRowScrollIndex = null;
      } else {
        queueScroll(rowIdx, align);
      }
    } else if (filterMode !== "all") {
      filterMode = "all";
      queueScroll(lineIdx0, align);
    }
  }

  function focusMatchIndex(res: ExcelJsonSearchResult, nextIdx: number, immediate: boolean): void {
    activeMatchIdx = nextIdx;
    const lineNo = (res.matchLines[nextIdx] ?? 0) + 1;
    activeRecordId = null;
    notifyHighlight(lineNo);
    scrollToLine(lineNo, { immediate });
  }

  function jumpToLine(
    lineNo: number,
    recordId: string | null = null,
    forceExitFilter = false,
  ): void {
    if (activeContent === null || activeContent.index.lineCount === 0) return;
    const clamped = Math.max(1, Math.min(activeContent.index.lineCount, lineNo));
    clientError = null;
    activeRecordId = recordId;
    notifyHighlight(clamped);
    scrollToLine(clamped, { forceExitFilter });
    syncUrlNow();
  }

  function clearSearchDebounce(): void {
    if (searchDebounceTimer !== null) clearTimeout(searchDebounceTimer);
    searchDebounceTimer = null;
  }

  function applyQueryCommit(nextQuery: string, autoJump: boolean, immediateUrl = false): void {
    const startFromLine = highlightLine !== null ? highlightLine - 1 : getCurrentVisibleLine0();
    committedQuery = nextQuery;
    onSearchStateChange?.(committedQuery, caseSensitive, useRegex);
    const syncUrl = immediateUrl ? syncUrlNow : scheduleUrlSync;
    if (!nextQuery) {
      activeMatchIdx = -1;
      filterMode = "all";
      if (viewportEl === null) scrollTop = 0;
      syncUrl();
      return;
    }
    if (!hasSearchMatches || searchResult === null) {
      activeMatchIdx = -1;
      syncUrl();
      return;
    }
    if (autoJump)
      focusMatchIndex(searchResult, findMatchIndexForLine(searchResult, startFromLine), false);
    else activeMatchIdx = 0;
    syncUrl();
  }

  function handleFindInput(event: Event & { currentTarget: HTMLInputElement }): void {
    findInput = event.currentTarget.value;
    onSearchStateChange?.(findInput, caseSensitive, useRegex);
    clearSearchDebounce();
    const captured = findInput;
    searchDebounceTimer = setTimeout(() => {
      searchDebounceTimer = null;
      applyQueryCommit(captured, true, false);
    }, SEARCH_DEBOUNCE_MS);
  }

  function flushPendingSearch(): boolean {
    clearSearchDebounce();
    if (committedQuery === findInput) return false;
    applyQueryCommit(findInput, false, false);
    return true;
  }

  function stepMatch(delta: 1 | -1): void {
    const projectionChanged = flushPendingSearch();
    if (!hasSearchMatches || searchResult === null) return;
    const total = searchResult.totalMatches;
    const nextIdx =
      activeMatchIdx < 0 ? (delta > 0 ? 0 : total - 1) : (activeMatchIdx + delta + total) % total;
    focusMatchIndex(searchResult, nextIdx, !projectionChanged);
    syncUrlNow();
  }

  function clearFind(): void {
    clearSearchDebounce();
    findInput = "";
    applyQueryCommit("", false, true);
  }

  function toggleFindOption(which: "cs" | "regex"): void {
    if (which === "cs") caseSensitive = !caseSensitive;
    else useRegex = !useRegex;
    clearSearchDebounce();
    applyQueryCommit(findInput, findInput.length > 0, true);
  }

  function setFilterMode(nextMode: ExcelJsonFilterMode): void {
    if (filterMode === nextMode) return;
    filterMode = nextMode;
    const line0 =
      hasSearchMatches && searchResult !== null && activeMatchIdx >= 0
        ? (searchResult.matchLines[activeMatchIdx] ?? -1)
        : -1;
    if (activeContent !== null && line0 >= 0) {
      queueScroll(Math.max(0, findDisplayRowForLine(projection, line0)), "center");
      return;
    }
    scrollTop = 0;
    if (viewportEl !== null) viewportEl.scrollTop = 0;
  }

  function handleFindKeydown(event: KeyboardEvent): void {
    if (event.key === "Enter") {
      event.preventDefault();
      if (
        event.isComposing ||
        (lastCompositionEndAt !== null && Math.abs(event.timeStamp - lastCompositionEndAt) < 50)
      ) {
        return;
      }
      if (flushPendingSearch()) {
        if (hasSearchMatches && searchResult !== null) {
          focusMatchIndex(searchResult, event.shiftKey ? searchResult.totalMatches - 1 : 0, false);
        }
        syncUrlNow();
      } else {
        stepMatch(event.shiftKey ? -1 : 1);
      }
    } else if (event.key === "Escape") {
      if (findInput.length > 0) {
        event.preventDefault();
        event.stopPropagation();
        clearFind();
      } else if (!isExpanded) {
        findInputEl?.blur();
      }
    }
  }

  function submitJump(event: SubmitEvent): void {
    event.preventDefault();
    if (activeContent === null) return;
    const target = parseJumpInput(jumpInput, { defaultBare: "line" });
    if (target === null) return;
    if (target.kind === "line") {
      jumpToLine(target.line);
      return;
    }
    const resolvedLine = resolveRecordStartLine(
      activeContent.index,
      target.recordId,
      activePrimaryAnn?.lines ?? null,
    );
    if (resolvedLine === null) {
      clientError = i18n.fmt(f.jsonRecordNotFound, { record: target.recordId, filename });
      return;
    }
    jumpToLine(resolvedLine, target.recordId);
  }

  function setExpanded(nextExpanded: boolean): void {
    if (isExpanded === nextExpanded) return;
    savedAnchorRowIndex = viewportRange.visibleStart;
    clearVirtualCache();
    isExpanded = nextExpanded;
    onExpandedChange?.(nextExpanded);
    if (!nextExpanded) scheduleRaf(() => expandButtonEl?.focus());
  }

  function flushMeasuredHeights(): void {
    measureRafId = null;
    const currentRange = viewportRange;
    const { changed, anchorDelta } = measureBatch.flush(heightModel, currentRange.visibleStart);
    if (!changed) return;
    if (
      (anchorDelta !== 0 || heightModel.isScaled) &&
      viewportEl !== null &&
      viewportEl.scrollTop > 0
    ) {
      const vh = Math.max(1, viewportEl.clientHeight || viewportHeight);
      const nextPhys = heightModel.logicalToPhysicalScroll(
        Math.max(0, currentRange.logicalScrollTop + anchorDelta),
        vh,
      );
      if (Math.abs(nextPhys - viewportEl.scrollTop) >= 0.5) {
        viewportEl.scrollTop = nextPhys;
        scrollTop = nextPhys;
      }
    }
    heightRevision += 1;
  }

  const scheduleRaf = (fn: () => void): (() => void) | undefined => {
    if (typeof window === "undefined") return undefined;
    const id = window.requestAnimationFrame(fn);
    return () => window.cancelAnimationFrame(id);
  };

  const attachObservedRow: Attachment<HTMLElement> = (node) => {
    if (typeof ResizeObserver === "undefined") return;
    rowObserver ??= new ResizeObserver((entries) => {
      let queued = false;
      const activeModel = heightModel;
      for (const entry of entries) {
        const rawIdx = (entry.target as HTMLElement).dataset.rowIndex;
        const rowIdx = rawIdx !== undefined ? Number.parseInt(rawIdx, 10) : Number.NaN;
        const measured = entry.borderBoxSize?.[0]?.blockSize ?? entry.contentRect.height;
        if (Number.isFinite(rowIdx) && measured > 0) {
          measureBatch.record(activeModel, rowIdx, measured);
          queued = true;
        }
      }
      if (queued && measureRafId === null && typeof window !== "undefined") {
        measureRafId = window.requestAnimationFrame(flushMeasuredHeights);
      }
    });
    rowObserver.observe(node);
    return () => rowObserver?.unobserve(node);
  };

  const bindEl =
    <E extends HTMLElement>(get: () => E | null, set: (el: E | null) => void): Attachment<E> =>
    (node) => {
      set(node);
      return () => {
        if (get() === node) set(null);
      };
    };

  const syncContentFetch = createFetchAttachment({
    key: () => (void retryCounter, contentKey),
    shouldSkip: () => getCachedExcelContent(shortSha, queryState.channel, filename) !== null,
    fetch: (signal) =>
      fetchExcelContent({ shortSha, channel: queryState.channel, filename }, signal),
    onSuccess: (entry) => {
      errKeys.content = null;
      loadedContent = entry;
    },
    onError: (key) => (errKeys.content = key),
  });

  const makeAnnFetch = (
    slot: "primary" | "secondary",
    getKey: () => string | null,
    getLocale: () => Locale | null,
  ): Attachment =>
    createFetchAttachment({
      key: () => (void retryCounter, hasHashes && showAnnotations ? getKey() : null),
      shouldSkip: () => {
        const loc = getLocale();
        return (
          loc === null ||
          getCachedExcelAnnotations(shortSha, queryState.channel, filename, loc) !== null
        );
      },
      fetch: (signal) =>
        fetchExcelAnnotations(
          { shortSha, channel: queryState.channel, filename, locale: getLocale()! },
          signal,
        ),
      onSuccess: (entry) => {
        errKeys[slot] = null;
        loadedAnns = { ...loadedAnns, [slot]: entry };
      },
      onError: (key) => (errKeys[slot] = key),
    });

  const syncPrimaryAnnFetch = makeAnnFetch(
    "primary",
    () => primaryAnnKey,
    () => queryState.locale,
  );
  const syncSecondaryAnnFetch = makeAnnFetch(
    "secondary",
    () => secondaryAnnKey,
    () => secondaryLocale,
  );

  function landOnInitialLine(lineNo: number): void {
    clientError = null;
    notifyHighlight(lineNo);
    if (hasSearchMatches && searchResult !== null) {
      activeMatchIdx = findMatchIndexForLine(searchResult, lineNo - 1);
    }
    scrollToLine(lineNo);
  }

  function resolveInitialRecord(
    content: ExcelContentCacheEntry,
    recordId: string,
    ann: ExcelLocaleAnnotations | null,
    canWait: boolean,
  ): void {
    const line = resolveRecordStartLine(content.index, recordId, ann?.lines ?? null);
    if (line !== null) landOnInitialLine(line);
    else if (canWait) pendingRecordRetryAfterAnn = true;
    else clientError = i18n.fmt(f.jsonRecordNotFound, { record: recordId, filename });
  }

  const syncInitialTarget: Attachment<HTMLElement> = () => {
    const content = activeContent;
    const primaryAnn = activePrimaryAnn;
    const primaryFailed = primaryAnnKey !== null && errKeys.primary === primaryAnnKey;
    if (content === null) return;
    if (
      pendingRecordRetryAfterAnn &&
      queryState.record !== null &&
      (primaryAnn !== null || primaryFailed)
    ) {
      pendingRecordRetryAfterAnn = false;
      untrack(() => resolveInitialRecord(content, queryState.record!, primaryAnn, false));
      return;
    }
    const targetSig = `${content.key}|${queryState.line ?? ""}|${queryState.record ?? ""}|${queryState.q}|${queryState.cs ? 1 : 0}|${queryState.regex ? 1 : 0}`;
    if (initialTargetHandledKey === targetSig) return;
    initialTargetHandledKey = targetSig;
    untrack(() => {
      if (queryState.record !== null) {
        resolveInitialRecord(
          content,
          queryState.record,
          primaryAnn,
          hasHashes && primaryAnn === null && !primaryFailed,
        );
      } else if (queryState.line !== null) {
        landOnInitialLine(Math.max(1, Math.min(content.index.lineCount, queryState.line)));
      } else if (hasSearchMatches && searchResult !== null) {
        focusMatchIndex(searchResult, 0, true);
      }
    });
  };

  const attachViewport: Attachment<HTMLDivElement> = (node) => {
    viewportEl = node;
    if (node.clientHeight > 0) viewportHeight = node.clientHeight;
    if (node.clientWidth > 0) viewportWidth = node.clientWidth;
    if (pendingRowScrollIndex === null && savedAnchorRowIndex === null) scrollTop = node.scrollTop;
    let resizeObs: ResizeObserver | null = null;
    if (typeof ResizeObserver !== "undefined") {
      resizeObs = new ResizeObserver((entries) => {
        const rect = entries[0]?.contentRect;
        if (!rect) return;
        if (rect.height > 0) viewportHeight = rect.height;
        if (rect.width > 0) {
          const prevW = viewportWidth;
          viewportWidth = rect.width;
          if (Math.abs(rect.width - prevW) >= 24) {
            clearVirtualCache();
            heightRevision += 1;
          }
        }
      });
      resizeObs.observe(node);
    }
    const cancelRaf = scheduleRaf(() => {
      if (viewportEl !== node) return;
      if (pendingRowScrollIndex !== null) {
        applyRowScroll(node, heightModel, pendingRowScrollIndex, pendingScrollAlign);
        pendingRowScrollIndex = null;
      } else if (savedAnchorRowIndex !== null) {
        applyRowScroll(node, heightModel, savedAnchorRowIndex, "start");
        savedAnchorRowIndex = null;
      } else {
        scrollTop = node.scrollTop;
      }
    });
    return () => {
      cancelRaf?.();
      resizeObs?.disconnect();
      if (viewportEl === node) {
        viewportEl = null;
        prevHeightModel = null;
        prevProjection = null;
      }
    };
  };

  const syncPendingScroll: Attachment<HTMLDivElement> = (node) => {
    const currentModel = heightModel;
    const currentProj = projection;
    void scrollRequestSeq;
    const oldModel = prevHeightModel;
    const sameProjection =
      prevProjection === currentProj && oldModel !== null && oldModel !== currentModel;
    prevHeightModel = currentModel;
    prevProjection = currentProj;

    if (pendingRowScrollIndex !== null) {
      const [targetIdx, targetAlign] = [pendingRowScrollIndex, pendingScrollAlign];
      return scheduleRaf(() => {
        if (viewportEl !== node) return;
        applyRowScroll(node, currentModel, targetIdx, targetAlign);
        pendingRowScrollIndex = null;
      });
    }
    if (sameProjection && savedAnchorRowIndex === null && node.scrollTop > 0) {
      const oldRange = oldModel.computeViewportRange(
        node.scrollTop,
        Math.max(1, node.clientHeight || viewportHeight),
        0,
      );
      const curHl = untrack(() => highlightLine);
      const hlRow = curHl !== null ? findDisplayRowForLine(currentProj, curHl - 1) : -1;
      const useHl = hlRow >= oldRange.visibleStart && hlRow <= oldRange.visibleEnd;
      const anchorRow = useHl ? hlRow : oldRange.visibleStart;
      const anchorAlign: ScrollAlign = useHl ? "center" : "start";
      return scheduleRaf(() => {
        if (viewportEl === node && pendingRowScrollIndex === null) {
          applyRowScroll(node, currentModel, anchorRow, anchorAlign);
        }
      });
    }
  };

  const syncExpandDialog: Attachment<HTMLDialogElement> = (dialog) => {
    if (isExpanded) {
      if (!dialog.open) dialog.showModal();
    } else if (dialog.open) {
      dialog.close();
    }
  };

  const handleRetry = (): void => {
    errKeys = { content: null, primary: null, secondary: null };
    retryCounter += 1;
  };
</script>

<svelte:window
  onkeydown={(event) => {
    if (
      !historyOpen &&
      (event.metaKey || event.ctrlKey) &&
      !event.altKey &&
      event.key.toLowerCase() === "f"
    ) {
      event.preventDefault();
      findInputEl?.focus();
      findInputEl?.select();
    }
  }}
/>

{#snippet highlightedToken(
  token: string,
  startCol: number,
  spans: readonly LineMatchSpan[],
  tokenClass = "",
)}
  {#if spans.length === 0}<span lang="en" class={tokenClass}>{token}</span>{:else}{const segs =
      $derived(splitTokenWithHighlights(token, startCol, spans))}<span lang="en" class={tokenClass}>
      {#each segs as seg, segIdx (segIdx)}{#if seg.hit}<mark
            class={cn(
              "rounded-[2px] px-0",
              seg.active
                ? "bg-primary text-primary-foreground ring-1 ring-primary"
                : "bg-mark text-mark-foreground",
            )}
          >
            {seg.text}
          </mark>{:else}{seg.text}{/if}{/each}
    </span>{/if}
{/snippet}

{#snippet annotationValue(
  text: string | null | undefined,
  lang: string,
  locale: string,
  loading: boolean,
  block: boolean,
  toneClass = "text-foreground",
)}
  {#if text != null}
    {#if block}
      <div {lang} class="text-xs leading-snug break-words whitespace-pre-wrap text-foreground">
        {text}
      </div>
    {:else}
      <span {lang} class={toneClass}>{text}</span>
    {/if}
  {:else if loading}
    <span
      lang={i18n.lang}
      class={cn("inline-flex items-center gap-1 text-muted-foreground italic", block && "text-xs")}
    >
      <LoaderCircle class="size-3 animate-spin" aria-hidden="true" />
      <span>{i18n.fmt(f.jsonLoadingLocale, { locale })}</span>
    </span>
  {:else}
    <span lang={i18n.lang} class={cn("text-muted-foreground italic", block && "text-xs")}>
      {i18n.fmt(f.unresolvedHash, { locale })}
    </span>
  {/if}
{/snippet}

{#snippet annContent(ann: ResolvedLineAnnotation, block: boolean)}
  {#if hasSecondary && secondaryLocale !== null}
    {const sides = $derived([
      [meta.locale, primaryLang, ann.text, false, false],
      [secondaryLocale, secondaryLang, ann.secondaryText, isSecondaryAnnLoading, true],
    ] as const)}
    {#if block}
      <div class="grid gap-1.5 md:grid-cols-2 md:gap-3">
        {#each sides as [loc, lang, txt, loading, isSec] (loc)}
          <div
            class={cn(
              "flex min-w-0 flex-col gap-0.5",
              isSec &&
                "border-t border-border-subtle pt-1.5 md:border-t-0 md:border-l md:pt-0 md:pl-3",
            )}
          >
            <span lang="en" class="font-mono text-[0.6875rem] font-medium text-muted-foreground">
              {loc}
            </span>
            {@render annotationValue(txt, lang, loc, loading, true)}
          </div>
        {/each}
      </div>
    {:else}
      {#each sides as [loc, lang, txt, loading, isSec] (loc)}
        {#if isSec}<span class="text-border" aria-hidden="true">|</span>{/if}
        <span class="inline-flex items-baseline gap-1">
          <span lang="en" class="font-mono text-[0.6875rem] font-medium text-muted-foreground/80">
            {loc}
          </span>
          {@render annotationValue(
            txt,
            lang,
            loc,
            loading,
            false,
            isSec ? "text-muted-foreground" : "text-foreground",
          )}
        </span>
      {/each}
    {/if}
  {:else}
    {@render annotationValue(ann.text, primaryLang, meta.locale, false, block)}
  {/if}
{/snippet}

{#snippet viewerCard(expandedMode: boolean)}
  <div
    class={cn(
      "flex flex-col overflow-hidden bg-card",
      expandedMode
        ? "h-full w-full"
        : "h-[clamp(26rem,calc(100dvh-15rem),54rem)] rounded-xl border border-border",
    )}
  >
    <div class="flex shrink-0 flex-col gap-2 border-b border-border bg-card px-2.5 py-2">
      <div class="flex flex-wrap items-center gap-2">
        <div
          class={cn(
            "flex h-8 min-w-0 flex-1 basis-56 items-center gap-1 rounded-lg border bg-surface-subtle px-2 transition-colors focus-within:border-ring focus-within:ring-2 focus-within:ring-ring/30",
            searchError !== null ? "border-diff-del-border" : "border-border",
          )}
        >
          <Search class="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
          <label
            for={expandedMode ? "excel-json-find-expanded" : "excel-json-find"}
            class="sr-only"
          >
            {f.jsonFindLabel}
          </label>
          <input
            id={expandedMode ? "excel-json-find-expanded" : "excel-json-find"}
            {@attach bindEl(
              () => findInputEl,
              (el) => (findInputEl = el),
            )}
            type="text"
            value={findInput}
            oninput={handleFindInput}
            onkeydown={handleFindKeydown}
            oncompositionend={(ev) => (lastCompositionEndAt = ev.timeStamp)}
            placeholder={f.jsonFindPlaceholder}
            aria-invalid={searchError !== null ? "true" : undefined}
            aria-describedby={searchError !== null ? "excel-json-regex-error" : undefined}
            spellcheck="false"
            autocomplete="off"
            class="h-full min-w-0 flex-1 bg-transparent font-mono text-base text-foreground placeholder:font-sans placeholder:text-xs placeholder:text-muted-foreground focus:outline-none md:text-xs"
          />

          {#if findInput.length > 0}
            <button
              type="button"
              onclick={clearFind}
              aria-label={f.jsonFindClear}
              title={f.jsonFindClear}
              class="inline-flex size-6 shrink-0 items-center justify-center rounded-sm text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
            >
              <X class="size-3.5" aria-hidden="true" />
            </button>
          {/if}

          {#each [["cs", caseSensitive, f.jsonCaseSensitive, "Aa"], ["regex", useRegex, f.jsonRegex, ".*"]] as const as [opt, pressed, label, glyph] (opt)}
            <button
              type="button"
              aria-pressed={pressed}
              aria-label={label}
              title={label}
              onclick={() => toggleFindOption(opt)}
              class={cn(
                "inline-flex h-6 min-w-6 shrink-0 items-center justify-center rounded-sm px-1.5 font-mono text-[0.6875rem] font-semibold transition-colors",
                pressed
                  ? "bg-primary text-primary-foreground"
                  : "text-muted-foreground hover:bg-muted hover:text-foreground",
              )}
            >
              <span lang="en">{glyph}</span>
            </button>
          {/each}

          {#if isQueryActive && searchResult !== null}
            <span class="mx-0.5 h-4 w-px shrink-0 bg-border" aria-hidden="true"></span>
            <span
              aria-live="polite"
              class={cn(
                "shrink-0 px-1 font-mono text-[0.6875rem] tabular-nums",
                searchResult.totalMatches === 0
                  ? "text-diff-del-foreground"
                  : "text-muted-foreground",
              )}
            >
              {matchCounterText}
            </span>
            {#each [[-1, ArrowUp, f.jsonPrevMatch], [1, ArrowDown, f.jsonNextMatch]] as const as [delta, Icon, label] (delta)}
              <button
                type="button"
                disabled={searchResult.totalMatches === 0}
                onclick={() => stepMatch(delta)}
                aria-label={label}
                title={label}
                class="inline-flex size-6 shrink-0 items-center justify-center rounded-sm text-muted-foreground transition-colors hover:bg-muted hover:text-foreground disabled:pointer-events-none disabled:opacity-40"
              >
                <Icon class="size-3.5" aria-hidden="true" />
              </button>
            {/each}
          {/if}
        </div>

        <form onsubmit={submitJump} class="flex shrink-0 items-center gap-1.5">
          <input
            type="text"
            bind:value={jumpInput}
            aria-label={f.jumpLabel}
            placeholder={f.jumpPlaceholderJson}
            class="h-8 w-40 min-w-0 rounded-lg border border-input bg-transparent px-2.5 py-1 text-base transition-colors outline-none placeholder:text-xs placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 md:text-sm md:placeholder:text-sm dark:bg-input/30"
          />
          <Button type="submit" variant="outline" disabled={activeContent === null}>
            <Crosshair class="size-3.5" aria-hidden="true" /><span>{f.jumpSubmit}</span>
          </Button>
        </form>

        {#if hasHashes}
          <button
            type="button"
            aria-pressed={showAnnotations}
            onclick={() => (showAnnotations = !showAnnotations)}
            class={cn(
              "inline-flex h-8 shrink-0 items-center gap-1.5 rounded-lg border px-2.5 text-xs font-medium transition-colors",
              showAnnotations
                ? "border-primary bg-primary text-primary-foreground"
                : "border-border bg-surface-subtle text-foreground hover:bg-muted",
            )}
          >
            <MessageSquareText class="size-3.5" aria-hidden="true" />
            <span>{f.jsonAnnotationsToggle}</span>
          </button>
        {/if}

        <button
          {@attach expandedMode
            ? undefined
            : bindEl(
                () => expandButtonEl,
                (el) => (expandButtonEl = el),
              )}
          type="button"
          onclick={() => setExpanded(!expandedMode)}
          aria-label={expandedMode ? f.jsonExitExpand : f.jsonExpand}
          title={expandedMode ? f.jsonExitExpand : f.jsonExpand}
          class="inline-flex h-8 shrink-0 items-center gap-1.5 rounded-lg border border-border bg-surface-subtle px-2.5 text-xs font-medium text-foreground transition-colors hover:bg-muted"
        >
          {#if expandedMode}
            <Minimize2 class="size-3.5" aria-hidden="true" /><span>{f.jsonExitExpand}</span>
          {:else}
            <Maximize2 class="size-3.5" aria-hidden="true" /><span>{f.jsonExpand}</span>
          {/if}
        </button>
      </div>

      <div
        class="flex flex-wrap items-center justify-between gap-2 border-t border-border-subtle pt-1.5 text-xs"
      >
        <div class="flex flex-wrap items-center gap-2">
          {#if expandedMode}
            <span lang="en" class="font-mono font-semibold text-foreground">{filename}</span>
            <span class="text-muted-foreground" aria-hidden="true">·</span>
          {/if}

          <span class="font-mono text-muted-foreground tabular-nums">
            {i18n.fmt(f.jsonFullLoaded, { total: i18n.num(displayedTotalLines) })}
          </span>

          {#if isAnnLoading}
            <span class="inline-flex items-center gap-1 text-muted-foreground">
              <LoaderCircle class="size-3 animate-spin" aria-hidden="true" />
              <span>{f.jsonLoadingAnnotations}</span>
            </span>
          {:else if isAnnError}
            <span class="inline-flex items-center gap-1.5 text-diff-del-foreground">
              <span>{f.jsonAnnotationsError}</span>
              <button
                type="button"
                onclick={handleRetry}
                class="font-medium underline hover:opacity-80 focus-visible:rounded-sm"
              >
                {f.jsonRetry}
              </button>
            </span>
          {/if}

          {#if searchError !== null}
            <span
              id="excel-json-regex-error"
              role="alert"
              class="font-mono text-diff-del-foreground"
            >
              {searchError}
            </span>
          {/if}

          {#if highlightLine !== null}
            <span
              class="inline-flex items-center gap-1 rounded-full border border-primary/35 bg-accent px-2 py-0.5 font-mono text-accent-foreground"
            >
              {i18n.fmt(f.jumpedToLine, { line: i18n.num(highlightLine) })}
            </span>
            {#if !expandedMode}
              <AppLink
                href={buildExcelFileUrl(filename, {
                  channel: queryState.channel,
                  locale: queryState.locale,
                  secondaryLocale: queryState.secondary_locale,
                  view: "records",
                  line: highlightLine,
                })}
                prefetch
                class="inline-flex items-center gap-1 font-medium text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-offset-2"
              >
                <LayoutList class="size-3.5" aria-hidden="true" />
                <span>{f.jsonOpenRecordView}</span>
              </AppLink>
            {/if}
          {/if}
        </div>

        {#if isQueryActive && searchResult !== null}
          <SegmentedToggle
            options={filterModeOptions}
            value={effectiveFilterMode}
            onSelect={setFilterMode}
            ariaLabel={f.jsonModeAriaLabel}
            size="sm"
            class="h-auto"
            buttonClass="h-6 tabular-nums"
          />
        {/if}
      </div>

      {#if combinedError !== null}
        <ErrorAlert compact message={combinedError} />
      {/if}
    </div>

    {#if isContentLoading || isContentError || (activeContent !== null && projection.rowCount === 0)}
      <div class="flex flex-1 flex-col items-center justify-center gap-2.5 p-8 text-center">
        {#if isContentLoading}
          <LoaderCircle class="size-5 animate-spin text-primary" aria-hidden="true" />
          <span class="text-sm text-muted-foreground">{f.jsonLoadingContent}</span>
        {:else if isContentError}
          <div class="flex items-center gap-2 text-sm text-diff-del-foreground">
            <CircleX class="size-4 shrink-0" aria-hidden="true" />
            <span>{f.jsonLoadError}</span>
          </div>
          <Button type="button" variant="outline" size="sm" onclick={handleRetry}>
            <RotateCw class="size-3.5" aria-hidden="true" /><span>{f.jsonRetry}</span>
          </Button>
        {:else if isQueryActive}
          <h2 class="text-sm font-semibold text-foreground">{f.jsonEmptyFilterTitle}</h2>
          <p class="max-w-md text-xs text-muted-foreground">{f.jsonEmptyFilterBody}</p>
          <Button type="button" variant="outline" size="sm" onclick={clearFind}>
            {f.filterClear}
          </Button>
        {:else}
          <p class="max-w-md text-xs text-muted-foreground">{f.emptyTableBody}</p>
        {/if}
      </div>
    {:else if activeContent !== null}
      <div
        {@attach attachViewport}
        {@attach syncPendingScroll}
        onscroll={(e) => (scrollTop = e.currentTarget.scrollTop)}
        style:--vp-w={`${Math.max(240, Math.floor(viewportWidth))}px`}
        class="relative min-h-0 flex-1 overflow-auto overscroll-contain py-1"
      >
        <div
          style:--spacer-h={`${viewportRange.physicalHeight}px`}
          class="relative h-[var(--spacer-h)] min-w-full overflow-y-clip"
        >
          <div
            style:--list-y={`${viewportRange.firstRowPhysicalTop}px`}
            class="absolute top-0 left-0 w-max min-w-full translate-y-[var(--list-y)]"
          >
            {#each visibleRowIndices as rowIdx (rowIdx)}
              {const rawEntry = $derived(
                projection.rows === null ? rowIdx : (projection.rows[rowIdx] ?? -1),
              )}
              {#if rawEntry < 0}
                <div
                  data-row-index={rowIdx}
                  {@attach attachObservedRow}
                  class="flex items-center gap-2 border-y border-border-subtle bg-surface-subtle/80 px-3 py-1.5 font-mono text-[0.6875rem] text-muted-foreground select-none"
                >
                  <span>⋯</span>
                  <span>{i18n.count(f.jsonHiddenLinesGap, -rawEntry)}</span>
                </div>
              {:else}
                {const lineNo = $derived(rawEntry + 1)}
                {const rawLine = $derived(getExcelLine(activeContent.index, rawEntry))}
                {const parsed = $derived(parseCanonicalJsonLine(rawLine))}
                {const lineSpans = $derived(
                  isQueryActive
                    ? getLineMatchSpans(rawLine, rawEntry, searchResult, activeMatchIdx)
                    : [],
                )}
                {const ann = $derived(resolveAnnotationForLine(lineNo))}
                {const inlineAnn = $derived(
                  showAnnotations &&
                    ann !== null &&
                    shouldInlineAnnotation(ann.text, ann.secondaryText, hasSecondary),
                )}
                {const indentEnd = $derived(parsed.indent.length)}
                {const colonEnd = $derived(
                  indentEnd + (parsed.keyToken?.length ?? 0) + parsed.colon.length,
                )}
                {const valEnd = $derived(colonEnd + parsed.valueToken.length)}
                <div
                  data-row-index={rowIdx}
                  {@attach attachObservedRow}
                  class={cn(
                    "flex flex-col border-l-2 transition-colors",
                    highlightLine === lineNo
                      ? "border-l-primary bg-excel-highlight"
                      : "border-l-transparent hover:bg-surface-subtle/60",
                  )}
                >
                  <div
                    class={cn(
                      "flex items-baseline gap-2.5 px-2.5 font-mono text-xs leading-snug",
                      inlineAnn ? "py-0.5" : "py-px",
                    )}
                  >
                    <button
                      type="button"
                      onclick={() => jumpToLine(lineNo, null, effectiveFilterMode === "lines")}
                      title={effectiveFilterMode === "lines" ? f.jsonRevealInContext : undefined}
                      class={cn(
                        "w-14 shrink-0 text-right text-[0.6875rem] tabular-nums select-none focus-visible:rounded-sm",
                        effectiveFilterMode === "lines"
                          ? "font-medium text-primary hover:underline"
                          : "text-muted-foreground/65 hover:text-primary",
                      )}
                    >
                      {lineNo}
                    </button>

                    <div class="min-w-0 flex-1 whitespace-pre">
                      {@render highlightedToken(
                        parsed.indent,
                        0,
                        lineSpans,
                      )}{#if parsed.keyToken !== null}{@render highlightedToken(
                          parsed.keyToken,
                          indentEnd,
                          lineSpans,
                          "text-code-key",
                        )}{@render highlightedToken(
                          parsed.colon,
                          indentEnd + parsed.keyToken.length,
                          lineSpans,
                          "text-muted-foreground",
                        )}{/if}{#if ann !== null}<button
                          type="button"
                          onclick={() => onOpenHistory(ann.key)}
                          title={i18n.fmt(f.jsonOpenHashHistory, { hash: ann.key })}
                          class="rounded-sm bg-accent/70 px-0.5 font-mono font-medium text-accent-foreground underline decoration-primary/40 underline-offset-2 transition-colors hover:bg-accent hover:text-primary"
                        >
                          {@render highlightedToken(parsed.valueToken, colonEnd, lineSpans)}
                        </button>{:else}{@render highlightedToken(
                          parsed.valueToken,
                          colonEnd,
                          lineSpans,
                          valueColorClass(parsed.valueKind),
                        )}{/if}{@render highlightedToken(
                        parsed.trailingComma,
                        valEnd,
                        lineSpans,
                        "text-muted-foreground",
                      )}{#if inlineAnn && ann !== null}<span
                          class="ml-2.5 inline-flex items-baseline gap-x-1.5 rounded-md border border-border-subtle bg-surface-subtle px-2 py-0.5 align-baseline font-sans text-xs leading-snug whitespace-nowrap"
                        >
                          {@render annContent(ann, false)}
                        </span>{/if}
                    </div>
                  </div>

                  {#if showAnnotations && ann !== null && !inlineAnn}
                    <div
                      class={cn(
                        "mr-3 mb-1 ml-16 rounded-md border border-border-subtle bg-surface-subtle px-2.5 py-1.5",
                        expandedMode
                          ? "max-w-[min(64rem,calc(var(--vp-w)-5rem))]"
                          : "max-w-[min(48rem,calc(var(--vp-w)-5rem))]",
                      )}
                    >
                      {@render annContent(ann, true)}
                    </div>
                  {/if}
                </div>
              {/if}
            {/each}
          </div>
        </div>
      </div>
    {/if}
  </div>
{/snippet}

<div
  {@attach syncContentFetch}
  {@attach syncPrimaryAnnFetch}
  {@attach syncSecondaryAnnFetch}
  {@attach syncInitialTarget}
  class="flex flex-col gap-2.5"
>
  {#if !isExpanded}
    {@render viewerCard(false)}
  {/if}

  <dialog
    {@attach syncExpandDialog}
    onclose={() => setExpanded(false)}
    aria-label={i18n.fmt(f.jsonDialogLabel, { filename })}
    class="fixed inset-0 m-auto h-[calc(100dvh-1rem)] max-h-none w-[calc(100vw-1rem)] max-w-none overflow-hidden rounded-xl border border-border bg-card p-0 text-foreground shadow-2xl sm:h-[calc(100dvh-2rem)] sm:w-[calc(100vw-2rem)]"
  >
    {#if isExpanded}
      {@render viewerCard(true)}
    {/if}
  </dialog>
</div>
