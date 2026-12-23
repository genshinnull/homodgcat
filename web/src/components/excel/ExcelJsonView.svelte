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

  import { AppLink } from "@/components/shared";
  import { Button } from "@/components/ui/button";
  import { Input } from "@/components/ui/input";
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
  import { formatMessage, getMessages, getUiLang } from "@/lib/i18n.svelte.ts";
  import { replaceInertiaUrlState } from "@/lib/inertia-history.ts";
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

  const uiLang = $derived(getUiLang());
  const t = $derived(getMessages(uiLang));
  const numberFormatter = $derived(new Intl.NumberFormat(uiLang));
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
  let loadedPrimaryAnn = $state.raw<ExcelLocaleAnnotations | null>(null);
  let loadedSecondaryAnn = $state.raw<ExcelLocaleAnnotations | null>(null);
  let contentErrorKey = $state<string | null>(null);
  let primaryAnnErrorKey = $state<string | null>(null);
  let secondaryAnnErrorKey = $state<string | null>(null);
  let retryCounter = $state(0);

  let showAnnotations = $state(true);
  let isExpanded = $derived.by<boolean>(() => {
    void contentKey;
    return false;
  });

  let findInput = $derived.by<string>(() => {
    void contentKey;
    return queryState.q;
  });
  let committedQuery = $derived.by<string>(() => {
    void contentKey;
    return queryState.q;
  });
  let caseSensitive = $derived.by<boolean>(() => {
    void contentKey;
    return queryState.cs;
  });
  let useRegex = $derived.by<boolean>(() => {
    void contentKey;
    return queryState.regex;
  });
  let filterMode = $derived.by<ExcelJsonFilterMode>(() => {
    void contentKey;
    return "all";
  });
  let activeMatchIdx = $derived.by<number>(() => {
    void contentKey;
    return -1;
  });

  let highlightLine = $derived.by<number | null>(() => {
    void contentKey;
    return queryState.line;
  });
  let activeRecordId = $derived.by<string | null>(() => {
    void contentKey;
    return queryState.record;
  });
  let jumpInput = $derived.by<string>(() => {
    void contentKey;
    return queryState.record !== null
      ? `#${queryState.record}`
      : queryState.line !== null
        ? `L${queryState.line}`
        : "";
  });
  let clientError = $derived.by<string | null>(() => {
    void contentKey;
    return null;
  });

  let scrollTop = $state(0);
  let viewportHeight = $state(520);
  let viewportWidth = $state(960);
  let heightRevision = $state(0);
  let scrollRequestSeq = $state(0);

  let viewportEl: HTMLDivElement | null = null;
  let findInputEl: HTMLInputElement | null = null;
  let expandButtonEl: HTMLButtonElement | null = null;
  let pendingRowScrollIndex: number | null = null;
  let pendingScrollAlign: "start" | "center" | "nearest" = "center";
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

  const activeContent = $derived<ExcelContentCacheEntry | null>(
    loadedContent !== null && loadedContent.key === contentKey
      ? loadedContent
      : getCachedExcelContent(shortSha, queryState.channel, filename),
  );

  const activePrimaryAnn = $derived<ExcelLocaleAnnotations | null>(
    primaryAnnKey === null
      ? null
      : loadedPrimaryAnn !== null && loadedPrimaryAnn.key === primaryAnnKey
        ? loadedPrimaryAnn
        : getCachedExcelAnnotations(shortSha, queryState.channel, filename, queryState.locale),
  );

  const activeSecondaryAnn = $derived<ExcelLocaleAnnotations | null>(
    secondaryAnnKey === null || secondaryLocale === null
      ? null
      : loadedSecondaryAnn !== null && loadedSecondaryAnn.key === secondaryAnnKey
        ? loadedSecondaryAnn
        : getCachedExcelAnnotations(shortSha, queryState.channel, filename, secondaryLocale),
  );

  const isContentError = $derived(activeContent === null && contentErrorKey === contentKey);
  const isContentLoading = $derived(activeContent === null && !isContentError);
  const isPrimaryAnnLoading = $derived(
    hasHashes &&
      showAnnotations &&
      primaryAnnKey !== null &&
      activePrimaryAnn === null &&
      primaryAnnErrorKey !== primaryAnnKey,
  );
  const isSecondaryAnnLoading = $derived(
    hasHashes &&
      showAnnotations &&
      secondaryAnnKey !== null &&
      activeSecondaryAnn === null &&
      secondaryAnnErrorKey !== secondaryAnnKey,
  );
  const isAnnLoading = $derived(isPrimaryAnnLoading || isSecondaryAnnLoading);
  const isAnnError = $derived(
    hasHashes &&
      showAnnotations &&
      ((primaryAnnKey !== null && primaryAnnErrorKey === primaryAnnKey) ||
        (secondaryAnnKey !== null && secondaryAnnErrorKey === secondaryAnnKey)),
  );

  const searchResult = $derived.by<ExcelJsonSearchResult | null>(() => {
    if (activeContent === null || committedQuery.length === 0) {
      return null;
    }
    return searchExcelJson(activeContent.index, committedQuery, {
      caseSensitive,
      regex: useRegex,
    });
  });

  const searchError = $derived(searchResult?.error ?? null);
  const isQueryActive = $derived(committedQuery.length > 0 && searchError === null);
  const effectiveFilterMode = $derived<ExcelJsonFilterMode>(isQueryActive ? filterMode : "all");

  const projection = $derived.by<ExcelDisplayProjection>(() => {
    if (activeContent === null) {
      return { mode: "all", rowCount: 0, rows: null };
    }
    return buildDisplayProjection(activeContent.index, searchResult, effectiveFilterMode);
  });

  function estimateBlockAnnotationHeight(
    primaryText: string | null,
    secondaryText: string | null,
    bilingual: boolean,
  ): number {
    const primaryLines =
      primaryText === null
        ? 1
        : primaryText
            .split("\n")
            .reduce((sum, seg) => sum + Math.max(1, Math.ceil(seg.length / 56)), 0);
    if (!bilingual) {
      return DEFAULT_ROW_HEIGHT + 22 + Math.min(28, primaryLines) * 17;
    }
    const secondaryLines =
      secondaryText === null
        ? 1
        : secondaryText
            .split("\n")
            .reduce((sum, seg) => sum + Math.max(1, Math.ceil(seg.length / 44)), 0);
    return DEFAULT_ROW_HEIGHT + 42 + Math.min(28, Math.max(primaryLines, secondaryLines)) * 17;
  }

  function resolveAnnotationForLine(lineNo: number): ResolvedLineAnnotation | null {
    if (!hasHashes || activePrimaryAnn === null) {
      return null;
    }
    const primary = lookupAnnotationAtLine(activePrimaryAnn, lineNo);
    if (primary === null) {
      return null;
    }
    const secondary =
      hasSecondary && activeSecondaryAnn !== null
        ? lookupAnnotationAtLine(activeSecondaryAnn, lineNo)
        : null;
    return {
      key: primary.key,
      text: primary.text,
      secondaryText: secondary !== null ? secondary.text : null,
    };
  }

  const heightModel = $derived.by<VirtualHeightModel>(() => {
    const count = projection.rowCount;
    const model = new VirtualHeightModel(count, DEFAULT_ROW_HEIGHT);
    if (count === 0) {
      return model;
    }
    const rows = projection.rows;
    if (rows !== null) {
      for (let r = 0; r < count; r += 1) {
        const val = rows[r] ?? -1;
        if (val < 0) {
          model.setEstimatedHeight(r, GAP_ROW_HEIGHT);
        } else if (showAnnotations && activePrimaryAnn !== null) {
          const ann = resolveAnnotationForLine(val + 1);
          if (ann !== null) {
            const inline = shouldInlineAnnotation(ann.text, ann.secondaryText, hasSecondary);
            model.setEstimatedHeight(
              r,
              inline
                ? INLINE_ANN_ROW_HEIGHT
                : estimateBlockAnnotationHeight(ann.text, ann.secondaryText, hasSecondary),
            );
          }
        }
      }
    } else if (showAnnotations && activePrimaryAnn !== null) {
      const annLines = activePrimaryAnn.lines;
      for (let i = 0; i < annLines.length; i += 1) {
        const lineNo = annLines[i]!;
        const rowIdx = lineNo - 1;
        if (rowIdx < 0 || rowIdx >= count) {
          continue;
        }
        const ann = resolveAnnotationForLine(lineNo);
        if (ann !== null) {
          const inline = shouldInlineAnnotation(ann.text, ann.secondaryText, hasSecondary);
          model.setEstimatedHeight(
            rowIdx,
            inline
              ? INLINE_ANN_ROW_HEIGHT
              : estimateBlockAnnotationHeight(ann.text, ann.secondaryText, hasSecondary),
          );
        }
      }
    }
    return model;
  });

  const viewportRange = $derived.by(() => {
    void heightRevision;
    return heightModel.computeViewportRange(scrollTop, viewportHeight, OVERSCAN);
  });

  const visibleRowIndices = $derived.by<readonly number[]>(() => {
    if (viewportRange.endIndex < viewportRange.startIndex) {
      return [];
    }
    const out: number[] = [];
    for (let r = viewportRange.startIndex; r <= viewportRange.endIndex; r += 1) {
      out.push(r);
    }
    return out;
  });

  const combinedError = $derived(clientError ?? error);

  const displayedTotalLines = $derived(
    activeContent !== null ? activeContent.index.lineCount : meta.total_lines,
  );

  const matchCounterText = $derived.by<string>(() => {
    if (!isQueryActive || searchResult === null) {
      return "";
    }
    if (searchResult.totalMatches === 0) {
      return t.excel.file.jsonNoMatches;
    }
    const current = activeMatchIdx >= 0 ? activeMatchIdx + 1 : 0;
    const template = searchResult.matchesCapped
      ? t.excel.file.jsonMatchCounterCapped
      : t.excel.file.jsonMatchCounter;
    return formatMessage(template, {
      current: formatCount(current),
      total: formatCount(searchResult.totalMatches),
    });
  });

  onDestroy(() => {
    if (searchDebounceTimer !== null) {
      clearTimeout(searchDebounceTimer);
      searchDebounceTimer = null;
    }
    if (urlSyncTimer !== null) {
      clearTimeout(urlSyncTimer);
      urlSyncTimer = null;
    }
    if (measureRafId !== null && typeof window !== "undefined") {
      window.cancelAnimationFrame(measureRafId);
      measureRafId = null;
    }
    if (rowObserver !== null) {
      rowObserver.disconnect();
      rowObserver = null;
    }
    measureBatch.clear();
  });

  function formatCount(value: number): string {
    return numberFormatter.format(value);
  }

  function valueColorClass(kind: "string" | "number" | "keyword" | "punct"): string {
    if (kind === "string") {
      return "text-code-string";
    }
    if (kind === "number") {
      return "text-code-number";
    }
    if (kind === "keyword") {
      return "text-code-keyword";
    }
    return "text-muted-foreground";
  }

  function buildRecordViewLineHref(line: number): string {
    return buildExcelFileUrl(filename, {
      channel: queryState.channel,
      locale: queryState.locale,
      secondaryLocale: queryState.secondary_locale,
      view: "records",
      line,
    });
  }

  function syncUrlNow(): void {
    if (urlSyncTimer !== null) {
      clearTimeout(urlSyncTimer);
      urlSyncTimer = null;
    }
    if (typeof window === "undefined") {
      return;
    }
    const nextUrl = buildExcelFileUrl(filename, {
      channel: queryState.channel,
      locale: queryState.locale,
      secondaryLocale: queryState.secondary_locale,
      view: "json",
      q: committedQuery,
      cs: caseSensitive,
      regex: useRegex,
      line: activeRecordId === null ? highlightLine : null,
      record: activeRecordId,
    });
    replaceInertiaUrlState(nextUrl, {
      ...queryState,
      q: committedQuery,
      cs: caseSensitive,
      regex: useRegex,
      line: activeRecordId === null ? highlightLine : null,
      record: activeRecordId,
    });
  }

  function scheduleUrlSync(): void {
    if (typeof window === "undefined") {
      return;
    }
    if (urlSyncTimer !== null) {
      clearTimeout(urlSyncTimer);
    }
    urlSyncTimer = setTimeout(() => {
      urlSyncTimer = null;
      syncUrlNow();
    }, URL_SYNC_DEBOUNCE_MS);
  }

  function findMatchIndexForLine(res: ExcelJsonSearchResult, lineIdx0: number): number {
    const matchLines = res.matchLines;
    let firstAfter = -1;
    for (let i = 0; i < matchLines.length; i += 1) {
      const ln = matchLines[i] ?? 0;
      if (ln === lineIdx0) {
        return i;
      }
      if (firstAfter === -1 && ln > lineIdx0) {
        firstAfter = i;
      }
    }
    return firstAfter !== -1 ? firstAfter : 0;
  }

  function getCurrentVisibleLine0(): number {
    if (projection.rows === null) {
      return viewportRange.visibleStart;
    }
    for (let r = viewportRange.visibleStart; r < projection.rowCount; r += 1) {
      const entry = projection.rows[r] ?? -1;
      if (entry >= 0) {
        return entry;
      }
    }
    return 0;
  }

  function notifyHighlightChange(nextLine: number | null): void {
    highlightLine = nextLine;
    onHighlightLineChange?.(nextLine);
  }

  function notifySearchStateChange(): void {
    onSearchStateChange?.(committedQuery, caseSensitive, useRegex);
  }

  function queueScrollToDisplayRow(
    rowIndex: number,
    align: "start" | "center" | "nearest" = "center",
  ): void {
    pendingRowScrollIndex = rowIndex;
    pendingScrollAlign = align;
    scrollRequestSeq += 1;
  }

  function scrollToDisplayRow(
    rowIndex: number,
    align: "start" | "center" | "nearest" = "center",
  ): void {
    if (rowIndex < 0 || rowIndex >= heightModel.count) {
      return;
    }
    if (viewportEl === null) {
      queueScrollToDisplayRow(rowIndex, align);
      return;
    }
    const targetTop = heightModel.computeScrollTopForRow(
      rowIndex,
      Math.max(1, viewportEl.clientHeight || viewportHeight),
      align,
      viewportEl.scrollTop,
    );
    viewportEl.scrollTop = targetTop;
    scrollTop = targetTop;
    pendingRowScrollIndex = null;
  }

  function scrollToLineNumber(
    lineNo: number,
    align: "start" | "center" | "nearest" = "center",
    allowExitFilter = true,
  ): void {
    if (activeContent === null || activeContent.index.lineCount === 0) {
      return;
    }
    const clampedLine = Math.max(1, Math.min(activeContent.index.lineCount, lineNo));
    const lineIdx0 = clampedLine - 1;
    const rowIdx = findDisplayRowForLine(projection, lineIdx0);
    if (rowIdx === -1 && allowExitFilter && filterMode !== "all") {
      filterMode = "all";
      queueScrollToDisplayRow(lineIdx0, align);
      return;
    }
    if (rowIdx !== -1) {
      scrollToDisplayRow(rowIdx, align);
    }
  }

  function jumpToLine(lineNo: number, recordId: string | null = null): void {
    if (activeContent === null || activeContent.index.lineCount === 0) {
      return;
    }
    const clamped = Math.max(1, Math.min(activeContent.index.lineCount, lineNo));
    clientError = null;
    activeRecordId = recordId;
    notifyHighlightChange(clamped);
    scrollToLineNumber(clamped, "center", true);
    syncUrlNow();
  }

  function applyQueryCommit(nextQuery: string, autoJump: boolean, immediateUrl = false): void {
    const startFromLine = highlightLine !== null ? highlightLine - 1 : getCurrentVisibleLine0();
    committedQuery = nextQuery;
    notifySearchStateChange();
    const syncUrl = immediateUrl ? syncUrlNow : scheduleUrlSync;
    if (nextQuery.length === 0) {
      activeMatchIdx = -1;
      filterMode = "all";
      if (viewportEl === null) {
        scrollTop = 0;
      }
      syncUrl();
      return;
    }
    if (activeContent === null) {
      syncUrl();
      return;
    }
    const res = searchResult;
    if (res === null || res.error !== null || res.totalMatches === 0) {
      activeMatchIdx = -1;
      syncUrl();
      return;
    }
    if (autoJump) {
      const nextIdx = findMatchIndexForLine(res, startFromLine);
      activeMatchIdx = nextIdx;
      const lineIdx0 = res.matchLines[nextIdx] ?? 0;
      activeRecordId = null;
      notifyHighlightChange(lineIdx0 + 1);
      const rowIdx = findDisplayRowForLine(projection, lineIdx0);
      if (rowIdx !== -1) {
        queueScrollToDisplayRow(rowIdx, "center");
      }
    } else {
      activeMatchIdx = 0;
    }
    syncUrl();
  }

  function handleFindInput(event: Event & { currentTarget: HTMLInputElement }): void {
    findInput = event.currentTarget.value;
    onSearchStateChange?.(findInput, caseSensitive, useRegex);
    if (searchDebounceTimer !== null) {
      clearTimeout(searchDebounceTimer);
    }
    const captured = findInput;
    searchDebounceTimer = setTimeout(() => {
      searchDebounceTimer = null;
      applyQueryCommit(captured, true, false);
    }, SEARCH_DEBOUNCE_MS);
  }

  function flushPendingSearch(): boolean {
    if (searchDebounceTimer !== null) {
      clearTimeout(searchDebounceTimer);
      searchDebounceTimer = null;
    }
    if (committedQuery !== findInput) {
      applyQueryCommit(findInput, false, false);
      return true;
    }
    return false;
  }

  function stepMatch(delta: 1 | -1): void {
    const projectionChanged = flushPendingSearch();
    if (searchResult === null || searchResult.error !== null || searchResult.totalMatches === 0) {
      return;
    }
    const total = searchResult.totalMatches;
    const nextIdx =
      activeMatchIdx < 0 ? (delta > 0 ? 0 : total - 1) : (activeMatchIdx + delta + total) % total;
    activeMatchIdx = nextIdx;
    const lineIdx0 = searchResult.matchLines[nextIdx] ?? 0;
    activeRecordId = null;
    notifyHighlightChange(lineIdx0 + 1);
    const rowIdx = findDisplayRowForLine(projection, lineIdx0);
    if (rowIdx !== -1) {
      if (projectionChanged || viewportEl === null) {
        queueScrollToDisplayRow(rowIdx, "center");
      } else {
        scrollToDisplayRow(rowIdx, "center");
      }
    } else if (filterMode !== "all") {
      filterMode = "all";
      queueScrollToDisplayRow(lineIdx0, "center");
    }
    syncUrlNow();
  }

  function clearFind(): void {
    if (searchDebounceTimer !== null) {
      clearTimeout(searchDebounceTimer);
      searchDebounceTimer = null;
    }
    findInput = "";
    committedQuery = "";
    activeMatchIdx = -1;
    filterMode = "all";
    if (viewportEl === null) {
      scrollTop = 0;
    }
    notifySearchStateChange();
    syncUrlNow();
  }

  function toggleCaseSensitive(): void {
    caseSensitive = !caseSensitive;
    if (searchDebounceTimer !== null) {
      clearTimeout(searchDebounceTimer);
      searchDebounceTimer = null;
    }
    applyQueryCommit(findInput, findInput.length > 0, true);
  }

  function toggleRegex(): void {
    useRegex = !useRegex;
    if (searchDebounceTimer !== null) {
      clearTimeout(searchDebounceTimer);
      searchDebounceTimer = null;
    }
    applyQueryCommit(findInput, findInput.length > 0, true);
  }

  function setFilterMode(nextMode: ExcelJsonFilterMode): void {
    if (filterMode === nextMode) {
      return;
    }
    const wasEmpty = projection.rowCount === 0;
    filterMode = nextMode;
    if (activeContent !== null && searchResult !== null && activeMatchIdx >= 0) {
      const targetLine0 = searchResult.matchLines[activeMatchIdx] ?? -1;
      if (targetLine0 >= 0) {
        const targetRow = findDisplayRowForLine(projection, targetLine0);
        queueScrollToDisplayRow(targetRow >= 0 ? targetRow : 0, "center");
        return;
      }
    }
    if (wasEmpty || viewportEl === null) {
      scrollTop = 0;
    }
    if (viewportEl !== null) {
      viewportEl.scrollTop = 0;
      scrollTop = 0;
    }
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
      const hadPending = committedQuery !== findInput;
      flushPendingSearch();
      if (hadPending) {
        if (searchResult !== null && searchResult.error === null && searchResult.totalMatches > 0) {
          const targetIdx = event.shiftKey ? searchResult.totalMatches - 1 : 0;
          activeMatchIdx = targetIdx;
          const lineIdx0 = searchResult.matchLines[targetIdx] ?? 0;
          activeRecordId = null;
          notifyHighlightChange(lineIdx0 + 1);
          const rowIdx = findDisplayRowForLine(projection, lineIdx0);
          if (rowIdx !== -1) {
            queueScrollToDisplayRow(rowIdx, "center");
          } else if (filterMode !== "all") {
            filterMode = "all";
            queueScrollToDisplayRow(lineIdx0, "center");
          }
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

  function handleWindowKeydown(event: KeyboardEvent): void {
    if (historyOpen) {
      return;
    }
    if ((event.metaKey || event.ctrlKey) && !event.altKey && event.key.toLowerCase() === "f") {
      event.preventDefault();
      if (findInputEl !== null) {
        findInputEl.focus();
        findInputEl.select();
      }
    }
  }

  function submitJump(event: SubmitEvent): void {
    event.preventDefault();
    if (activeContent === null) {
      return;
    }
    const target = parseJumpInput(jumpInput, { defaultBare: "line" });
    if (target === null) {
      return;
    }
    if (target.kind === "line") {
      jumpToLine(target.line, null);
      return;
    }
    const resolvedLine = resolveRecordStartLine(
      activeContent.index,
      target.recordId,
      activePrimaryAnn?.lines ?? null,
    );
    if (resolvedLine === null) {
      clientError = formatMessage(t.excel.file.jsonRecordNotFound, {
        record: target.recordId,
        filename,
      });
      return;
    }
    jumpToLine(resolvedLine, target.recordId);
  }

  function handleLineNumberClick(lineNo: number): void {
    if (effectiveFilterMode === "lines") {
      filterMode = "all";
      clientError = null;
      activeRecordId = null;
      notifyHighlightChange(lineNo);
      queueScrollToDisplayRow(Math.max(0, lineNo - 1), "center");
      syncUrlNow();
      return;
    }
    jumpToLine(lineNo, null);
  }

  function toggleExpanded(nextExpanded: boolean): void {
    if (isExpanded === nextExpanded) {
      return;
    }
    savedAnchorRowIndex = viewportRange.visibleStart;
    heightModel.clearMeasurements();
    measureBatch.clear();
    isExpanded = nextExpanded;
    onExpandedChange?.(nextExpanded);
    if (!nextExpanded && typeof window !== "undefined") {
      window.requestAnimationFrame(() => {
        expandButtonEl?.focus();
      });
    }
  }

  function handleDialogClose(): void {
    if (isExpanded) {
      savedAnchorRowIndex = viewportRange.visibleStart;
      heightModel.clearMeasurements();
      measureBatch.clear();
      isExpanded = false;
      onExpandedChange?.(false);
      if (typeof window !== "undefined") {
        window.requestAnimationFrame(() => {
          expandButtonEl?.focus();
        });
      }
    }
  }

  function flushMeasuredHeights(): void {
    measureRafId = null;
    const currentRange = viewportRange;
    const prevLogical = currentRange.logicalScrollTop;
    const { changed, anchorDelta } = measureBatch.flush(heightModel, currentRange.visibleStart);
    if (!changed) {
      return;
    }
    if (
      (anchorDelta !== 0 || heightModel.isScaled) &&
      viewportEl !== null &&
      viewportEl.scrollTop > 0
    ) {
      const vh = Math.max(1, viewportEl.clientHeight || viewportHeight);
      const nextLogical = Math.max(0, prevLogical + anchorDelta);
      const nextPhys = heightModel.logicalToPhysicalScroll(nextLogical, vh);
      if (Math.abs(nextPhys - viewportEl.scrollTop) >= 0.5) {
        viewportEl.scrollTop = nextPhys;
        scrollTop = nextPhys;
      }
    }
    heightRevision += 1;
  }

  function ensureRowObserver(): ResizeObserver | null {
    if (typeof ResizeObserver === "undefined") {
      return null;
    }
    if (rowObserver === null) {
      rowObserver = new ResizeObserver((entries) => {
        let queued = false;
        const activeModel = heightModel;
        for (const entry of entries) {
          const el = entry.target as HTMLElement;
          const rawIdx = el.dataset.rowIndex;
          if (rawIdx === undefined) {
            continue;
          }
          const rowIdx = Number.parseInt(rawIdx, 10);
          if (!Number.isFinite(rowIdx)) {
            continue;
          }
          const measured = entry.borderBoxSize?.[0]?.blockSize ?? entry.contentRect.height;
          if (measured > 0) {
            measureBatch.record(activeModel, rowIdx, measured);
            queued = true;
          }
        }
        if (queued && measureRafId === null && typeof window !== "undefined") {
          measureRafId = window.requestAnimationFrame(flushMeasuredHeights);
        }
      });
    }
    return rowObserver;
  }

  const attachObservedRow: Attachment<HTMLElement> = (node) => {
    const obs = ensureRowObserver();
    if (obs === null) {
      return;
    }
    obs.observe(node);
    return () => {
      obs.unobserve(node);
    };
  };

  const attachFindInput: Attachment<HTMLInputElement> = (node) => {
    findInputEl = node;
    return () => {
      if (findInputEl === node) {
        findInputEl = null;
      }
    };
  };

  const attachExpandButton: Attachment<HTMLButtonElement> = (node) => {
    expandButtonEl = node;
    return () => {
      if (expandButtonEl === node) {
        expandButtonEl = null;
      }
    };
  };

  const syncContentFetch: Attachment<HTMLElement> = () => {
    void retryCounter;
    const targetContentKey = contentKey;
    const targetChannel = queryState.channel;
    const targetFilename = filename;
    const targetSha = shortSha;
    if (getCachedExcelContent(targetSha, targetChannel, targetFilename) !== null) {
      return;
    }
    const controller = new AbortController();
    void fetchExcelContent(
      { shortSha: targetSha, channel: targetChannel, filename: targetFilename },
      controller.signal,
    )
      .then((entry) => {
        if (!controller.signal.aborted) {
          contentErrorKey = null;
          loadedContent = entry;
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          contentErrorKey = targetContentKey;
        }
      });
    return () => {
      controller.abort();
    };
  };

  const syncPrimaryAnnFetch: Attachment<HTMLElement> = () => {
    void retryCounter;
    const targetPrimaryKey = primaryAnnKey;
    const targetChannel = queryState.channel;
    const targetLocale = queryState.locale;
    const targetFilename = filename;
    const targetSha = shortSha;
    if (
      !hasHashes ||
      !showAnnotations ||
      targetPrimaryKey === null ||
      getCachedExcelAnnotations(targetSha, targetChannel, targetFilename, targetLocale) !== null
    ) {
      return;
    }
    const controller = new AbortController();
    void fetchExcelAnnotations(
      {
        shortSha: targetSha,
        channel: targetChannel,
        filename: targetFilename,
        locale: targetLocale,
      },
      controller.signal,
    )
      .then((entry) => {
        if (!controller.signal.aborted) {
          primaryAnnErrorKey = null;
          loadedPrimaryAnn = entry;
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          primaryAnnErrorKey = targetPrimaryKey;
        }
      });
    return () => {
      controller.abort();
    };
  };

  const syncSecondaryAnnFetch: Attachment<HTMLElement> = () => {
    void retryCounter;
    const targetSecondaryKey = secondaryAnnKey;
    const targetChannel = queryState.channel;
    const targetSecondary = secondaryLocale;
    const targetFilename = filename;
    const targetSha = shortSha;
    if (
      !hasHashes ||
      !showAnnotations ||
      targetSecondaryKey === null ||
      targetSecondary === null ||
      getCachedExcelAnnotations(targetSha, targetChannel, targetFilename, targetSecondary) !== null
    ) {
      return;
    }
    const controller = new AbortController();
    void fetchExcelAnnotations(
      {
        shortSha: targetSha,
        channel: targetChannel,
        filename: targetFilename,
        locale: targetSecondary,
      },
      controller.signal,
    )
      .then((entry) => {
        if (!controller.signal.aborted) {
          secondaryAnnErrorKey = null;
          loadedSecondaryAnn = entry;
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          secondaryAnnErrorKey = targetSecondaryKey;
        }
      });
    return () => {
      controller.abort();
    };
  };

  const syncInitialTarget: Attachment<HTMLElement> = () => {
    const content = activeContent;
    const primaryAnn = activePrimaryAnn;
    const primaryFailed = primaryAnnKey !== null && primaryAnnErrorKey === primaryAnnKey;
    if (content === null) {
      return;
    }
    const targetSig = `${content.key}|${queryState.line ?? ""}|${queryState.record ?? ""}|${queryState.q}|${queryState.cs ? 1 : 0}|${queryState.regex ? 1 : 0}`;
    if (
      pendingRecordRetryAfterAnn &&
      queryState.record !== null &&
      (primaryAnn !== null || primaryFailed)
    ) {
      pendingRecordRetryAfterAnn = false;
      untrack(() => {
        const retried =
          primaryAnn !== null
            ? resolveRecordStartLine(content.index, queryState.record!, primaryAnn.lines)
            : null;
        if (retried !== null) {
          clientError = null;
          notifyHighlightChange(retried);
          if (
            searchResult !== null &&
            searchResult.error === null &&
            searchResult.totalMatches > 0
          ) {
            activeMatchIdx = findMatchIndexForLine(searchResult, retried - 1);
          }
          scrollToLineNumber(retried, "center", true);
        } else {
          clientError = formatMessage(t.excel.file.jsonRecordNotFound, {
            record: queryState.record!,
            filename,
          });
        }
      });
      return;
    }
    if (initialTargetHandledKey === targetSig) {
      return;
    }
    initialTargetHandledKey = targetSig;
    untrack(() => {
      const hasSearchMatches =
        searchResult !== null && searchResult.error === null && searchResult.totalMatches > 0;
      if (queryState.record !== null) {
        const resolved = resolveRecordStartLine(
          content.index,
          queryState.record,
          primaryAnn?.lines ?? null,
        );
        if (resolved !== null) {
          clientError = null;
          notifyHighlightChange(resolved);
          if (hasSearchMatches && searchResult !== null) {
            activeMatchIdx = findMatchIndexForLine(searchResult, resolved - 1);
          }
          scrollToLineNumber(resolved, "center", true);
        } else if (hasHashes && primaryAnn === null && !primaryFailed) {
          pendingRecordRetryAfterAnn = true;
        } else {
          clientError = formatMessage(t.excel.file.jsonRecordNotFound, {
            record: queryState.record,
            filename,
          });
        }
      } else if (queryState.line !== null) {
        const clamped = Math.max(1, Math.min(content.index.lineCount, queryState.line));
        notifyHighlightChange(clamped);
        if (hasSearchMatches && searchResult !== null) {
          activeMatchIdx = findMatchIndexForLine(searchResult, clamped - 1);
        }
        scrollToLineNumber(clamped, "center", true);
      } else if (hasSearchMatches && searchResult !== null) {
        activeMatchIdx = 0;
        const firstLine0 = searchResult.matchLines[0] ?? 0;
        notifyHighlightChange(firstLine0 + 1);
        const rowIdx = findDisplayRowForLine(projection, firstLine0);
        if (rowIdx !== -1) {
          scrollToDisplayRow(rowIdx, "center");
        }
      }
    });
  };

  const attachViewport: Attachment<HTMLDivElement> = (node) => {
    viewportEl = node;
    const measuredH = node.clientHeight;
    if (measuredH > 0) {
      viewportHeight = measuredH;
    }
    const measuredW = node.clientWidth;
    if (measuredW > 0) {
      viewportWidth = measuredW;
    }
    if (pendingRowScrollIndex === null && savedAnchorRowIndex === null) {
      scrollTop = node.scrollTop;
    }
    let resizeObs: ResizeObserver | null = null;
    if (typeof ResizeObserver !== "undefined") {
      resizeObs = new ResizeObserver((entries) => {
        const rect = entries[0]?.contentRect;
        if (!rect) {
          return;
        }
        if (rect.height > 0) {
          viewportHeight = rect.height;
        }
        if (rect.width > 0) {
          const prevWidth = viewportWidth;
          viewportWidth = rect.width;
          if (Math.abs(rect.width - prevWidth) >= 24) {
            heightModel.clearMeasurements();
            measureBatch.clear();
            heightRevision += 1;
          }
        }
      });
      resizeObs.observe(node);
    }
    const frameId =
      typeof window !== "undefined"
        ? window.requestAnimationFrame(() => {
            if (viewportEl !== node) {
              return;
            }
            const vh = Math.max(1, node.clientHeight || viewportHeight);
            if (pendingRowScrollIndex !== null) {
              const target = heightModel.computeScrollTopForRow(
                pendingRowScrollIndex,
                vh,
                pendingScrollAlign,
                node.scrollTop,
              );
              node.scrollTop = target;
              scrollTop = target;
              pendingRowScrollIndex = null;
            } else if (savedAnchorRowIndex !== null) {
              const target = heightModel.computeScrollTopForRow(savedAnchorRowIndex, vh, "start");
              node.scrollTop = target;
              scrollTop = target;
              savedAnchorRowIndex = null;
            } else {
              scrollTop = node.scrollTop;
            }
          })
        : 0;
    return () => {
      if (frameId !== 0 && typeof window !== "undefined") {
        window.cancelAnimationFrame(frameId);
      }
      if (resizeObs !== null) {
        resizeObs.disconnect();
        resizeObs = null;
      }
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

    if (typeof window === "undefined") {
      return;
    }
    if (pendingRowScrollIndex !== null) {
      const targetIdx = pendingRowScrollIndex;
      const targetAlign = pendingScrollAlign;
      const frameId = window.requestAnimationFrame(() => {
        if (viewportEl !== node) {
          return;
        }
        const vh = Math.max(1, node.clientHeight || viewportHeight);
        const target = currentModel.computeScrollTopForRow(
          targetIdx,
          vh,
          targetAlign,
          node.scrollTop,
        );
        node.scrollTop = target;
        scrollTop = target;
        pendingRowScrollIndex = null;
      });
      return () => {
        window.cancelAnimationFrame(frameId);
      };
    }
    if (sameProjection && savedAnchorRowIndex === null && node.scrollTop > 0) {
      const vh = Math.max(1, node.clientHeight || viewportHeight);
      const oldRange = oldModel.computeViewportRange(node.scrollTop, vh, 0);
      let anchorRow = oldRange.visibleStart;
      let anchorAlign: "start" | "center" = "start";
      const curHighlight = untrack(() => highlightLine);
      if (curHighlight !== null) {
        const hlRow = findDisplayRowForLine(currentProj, curHighlight - 1);
        if (hlRow >= oldRange.visibleStart && hlRow <= oldRange.visibleEnd) {
          anchorRow = hlRow;
          anchorAlign = "center";
        }
      }
      const frameId = window.requestAnimationFrame(() => {
        if (viewportEl !== node || pendingRowScrollIndex !== null) {
          return;
        }
        const liveVh = Math.max(1, node.clientHeight || viewportHeight);
        const target = currentModel.computeScrollTopForRow(
          anchorRow,
          liveVh,
          anchorAlign,
          node.scrollTop,
        );
        node.scrollTop = target;
        scrollTop = target;
      });
      return () => {
        window.cancelAnimationFrame(frameId);
      };
    }
  };

  const syncExpandDialog: Attachment<HTMLDialogElement> = (dialog) => {
    if (isExpanded) {
      if (!dialog.open) {
        dialog.showModal();
      }
    } else if (dialog.open) {
      dialog.close();
    }
  };

  function handleViewportScroll(event: Event & { currentTarget: HTMLDivElement }): void {
    scrollTop = event.currentTarget.scrollTop;
  }

  function handleRetry(): void {
    contentErrorKey = null;
    primaryAnnErrorKey = null;
    secondaryAnnErrorKey = null;
    retryCounter += 1;
  }
</script>

<svelte:window onkeydown={handleWindowKeydown} />

{#snippet highlightedToken(
  token: string,
  startCol: number,
  spans: readonly LineMatchSpan[],
  tokenClass: string,
)}
  {#if spans.length === 0}
    <span lang="en" class={tokenClass}>{token}</span>
  {:else}
    {const segs = $derived(splitTokenWithHighlights(token, startCol, spans))}
    <span lang="en" class={tokenClass}>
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
    </span>
  {/if}
{/snippet}

{#snippet inlineAnnotationValue(
  text: string | null | undefined,
  lang: string,
  locale: string,
  toneClass: string,
  loading: boolean,
)}
  {#if text !== null && text !== undefined}
    <span {lang} class={toneClass}>{text}</span>
  {:else if loading}
    <span lang={uiLang} class="inline-flex items-center gap-1 text-muted-foreground italic">
      <LoaderCircle class="size-3 animate-spin" aria-hidden="true" />
      <span>{formatMessage(t.excel.file.jsonLoadingLocale, { locale })}</span>
    </span>
  {:else}
    <span lang={uiLang} class="text-muted-foreground italic">
      {formatMessage(t.excel.file.unresolvedHash, { locale })}
    </span>
  {/if}
{/snippet}

{#snippet blockAnnotationValue(
  text: string | null | undefined,
  lang: string,
  locale: string,
  loading: boolean,
)}
  {#if text !== null && text !== undefined}
    <div {lang} class="text-xs leading-snug break-words whitespace-pre-wrap text-foreground">
      {text}
    </div>
  {:else if loading}
    <span lang={uiLang} class="inline-flex items-center gap-1 text-xs text-muted-foreground italic">
      <LoaderCircle class="size-3 animate-spin" aria-hidden="true" />
      <span>{formatMessage(t.excel.file.jsonLoadingLocale, { locale })}</span>
    </span>
  {:else}
    <span lang={uiLang} class="text-xs text-muted-foreground italic">
      {formatMessage(t.excel.file.unresolvedHash, { locale })}
    </span>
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
            {t.excel.file.jsonFindLabel}
          </label>
          <input
            id={expandedMode ? "excel-json-find-expanded" : "excel-json-find"}
            {@attach attachFindInput}
            type="text"
            value={findInput}
            oninput={handleFindInput}
            onkeydown={handleFindKeydown}
            oncompositionend={(event) => {
              lastCompositionEndAt = event.timeStamp;
            }}
            placeholder={t.excel.file.jsonFindPlaceholder}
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
              aria-label={t.excel.file.jsonFindClear}
              title={t.excel.file.jsonFindClear}
              class="inline-flex size-6 shrink-0 items-center justify-center rounded-sm text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
            >
              <X class="size-3.5" aria-hidden="true" />
            </button>
          {/if}

          <button
            type="button"
            aria-pressed={caseSensitive}
            aria-label={t.excel.file.jsonCaseSensitive}
            title={t.excel.file.jsonCaseSensitive}
            onclick={toggleCaseSensitive}
            class={cn(
              "inline-flex h-6 min-w-6 shrink-0 items-center justify-center rounded-sm px-1.5 font-mono text-[0.6875rem] font-semibold transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
              caseSensitive
                ? "bg-primary text-primary-foreground"
                : "text-muted-foreground hover:bg-muted hover:text-foreground",
            )}
          >
            <span lang="en">Aa</span>
          </button>

          <button
            type="button"
            aria-pressed={useRegex}
            aria-label={t.excel.file.jsonRegex}
            title={t.excel.file.jsonRegex}
            onclick={toggleRegex}
            class={cn(
              "inline-flex h-6 min-w-6 shrink-0 items-center justify-center rounded-sm px-1.5 font-mono text-[0.6875rem] font-semibold transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
              useRegex
                ? "bg-primary text-primary-foreground"
                : "text-muted-foreground hover:bg-muted hover:text-foreground",
            )}
          >
            <span lang="en">.*</span>
          </button>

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
            <button
              type="button"
              disabled={searchResult.totalMatches === 0}
              onclick={() => stepMatch(-1)}
              aria-label={t.excel.file.jsonPrevMatch}
              title={t.excel.file.jsonPrevMatch}
              class="inline-flex size-6 shrink-0 items-center justify-center rounded-sm text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring disabled:pointer-events-none disabled:opacity-40"
            >
              <ArrowUp class="size-3.5" aria-hidden="true" />
            </button>
            <button
              type="button"
              disabled={searchResult.totalMatches === 0}
              onclick={() => stepMatch(1)}
              aria-label={t.excel.file.jsonNextMatch}
              title={t.excel.file.jsonNextMatch}
              class="inline-flex size-6 shrink-0 items-center justify-center rounded-sm text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring disabled:pointer-events-none disabled:opacity-40"
            >
              <ArrowDown class="size-3.5" aria-hidden="true" />
            </button>
          {/if}
        </div>

        <form onsubmit={submitJump} class="flex shrink-0 items-center gap-1.5">
          <Input
            type="text"
            bind:value={jumpInput}
            aria-label={t.excel.file.jumpLabel}
            placeholder={t.excel.file.jumpPlaceholderJson}
            class="w-40"
          />
          <Button type="submit" variant="outline" disabled={activeContent === null}>
            <Crosshair class="size-3.5" aria-hidden="true" />
            <span>{t.excel.file.jumpSubmit}</span>
          </Button>
        </form>

        {#if hasHashes}
          <button
            type="button"
            aria-pressed={showAnnotations}
            onclick={() => {
              showAnnotations = !showAnnotations;
            }}
            class={cn(
              "inline-flex h-8 shrink-0 items-center gap-1.5 rounded-lg border px-2.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
              showAnnotations
                ? "border-primary bg-primary text-primary-foreground"
                : "border-border bg-surface-subtle text-foreground hover:bg-muted",
            )}
          >
            <MessageSquareText class="size-3.5" aria-hidden="true" />
            <span>{t.excel.file.jsonAnnotationsToggle}</span>
          </button>
        {/if}

        {#if expandedMode}
          <button
            type="button"
            onclick={() => toggleExpanded(false)}
            aria-label={t.excel.file.jsonExitExpand}
            title={t.excel.file.jsonExitExpand}
            class="inline-flex h-8 shrink-0 items-center gap-1.5 rounded-lg border border-border bg-surface-subtle px-2.5 text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
          >
            <Minimize2 class="size-3.5" aria-hidden="true" />
            <span>{t.excel.file.jsonExitExpand}</span>
          </button>
        {:else}
          <button
            {@attach attachExpandButton}
            type="button"
            onclick={() => toggleExpanded(true)}
            aria-label={t.excel.file.jsonExpand}
            title={t.excel.file.jsonExpand}
            class="inline-flex h-8 shrink-0 items-center gap-1.5 rounded-lg border border-border bg-surface-subtle px-2.5 text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
          >
            <Maximize2 class="size-3.5" aria-hidden="true" />
            <span>{t.excel.file.jsonExpand}</span>
          </button>
        {/if}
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
            {formatMessage(t.excel.file.jsonFullLoaded, {
              total: formatCount(displayedTotalLines),
            })}
          </span>

          {#if isAnnLoading}
            <span class="inline-flex items-center gap-1 text-muted-foreground">
              <LoaderCircle class="size-3 animate-spin" aria-hidden="true" />
              <span>{t.excel.file.jsonLoadingAnnotations}</span>
            </span>
          {:else if isAnnError}
            <span class="inline-flex items-center gap-1.5 text-diff-del-foreground">
              <span>{t.excel.file.jsonAnnotationsError}</span>
              <button
                type="button"
                onclick={handleRetry}
                class="font-medium underline hover:opacity-80 focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
              >
                {t.excel.file.jsonRetry}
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
              {formatMessage(t.excel.file.jumpedToLine, { line: formatCount(highlightLine) })}
            </span>
            {#if !expandedMode}
              <AppLink
                href={buildRecordViewLineHref(highlightLine)}
                prefetch
                class="inline-flex items-center gap-1 font-medium text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
              >
                <LayoutList class="size-3.5" aria-hidden="true" />
                <span>{t.excel.file.jsonOpenRecordView}</span>
              </AppLink>
            {/if}
          {/if}
        </div>

        {#if isQueryActive && searchResult !== null}
          <div
            role="group"
            aria-label={t.excel.file.jsonModeAriaLabel}
            class="inline-flex items-center gap-0.5 rounded-lg border border-border bg-surface-subtle p-0.5"
          >
            <button
              type="button"
              aria-pressed={effectiveFilterMode === "all"}
              onclick={() => setFilterMode("all")}
              class={cn(
                "inline-flex h-6 items-center rounded-md px-2 text-xs transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                effectiveFilterMode === "all"
                  ? "bg-primary font-semibold text-primary-foreground"
                  : "text-muted-foreground hover:bg-muted hover:text-foreground",
              )}
            >
              {t.excel.file.jsonModeAll}
            </button>
            <button
              type="button"
              aria-pressed={effectiveFilterMode === "records"}
              onclick={() => setFilterMode("records")}
              class={cn(
                "inline-flex h-6 items-center rounded-md px-2 text-xs tabular-nums transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                effectiveFilterMode === "records"
                  ? "bg-primary font-semibold text-primary-foreground"
                  : "text-muted-foreground hover:bg-muted hover:text-foreground",
              )}
            >
              {formatMessage(t.excel.file.jsonModeRecords, {
                count: formatCount(searchResult.matchedRecordCount),
              })}
            </button>
            <button
              type="button"
              aria-pressed={effectiveFilterMode === "lines"}
              onclick={() => setFilterMode("lines")}
              class={cn(
                "inline-flex h-6 items-center rounded-md px-2 text-xs tabular-nums transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
                effectiveFilterMode === "lines"
                  ? "bg-primary font-semibold text-primary-foreground"
                  : "text-muted-foreground hover:bg-muted hover:text-foreground",
              )}
            >
              {formatMessage(t.excel.file.jsonModeLines, {
                count: formatCount(searchResult.uniqueMatchedLines.length),
              })}
            </button>
          </div>
        {/if}
      </div>
      {#if combinedError !== null}
        <div
          role="alert"
          class="flex items-start gap-2 rounded-lg border border-diff-del-border bg-diff-del px-3 py-2 text-xs text-diff-del-foreground"
        >
          <CircleX class="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />
          <span>{combinedError}</span>
        </div>
      {/if}
    </div>

    {#if isContentLoading}
      <div
        class="flex flex-1 flex-col items-center justify-center gap-2 p-8 text-sm text-muted-foreground"
      >
        <LoaderCircle class="size-5 animate-spin text-primary" aria-hidden="true" />
        <span>{t.excel.file.jsonLoadingContent}</span>
      </div>
    {:else if isContentError}
      <div class="flex flex-1 flex-col items-center justify-center gap-3 p-8 text-center">
        <div class="flex items-center gap-2 text-sm text-diff-del-foreground">
          <CircleX class="size-4 shrink-0" aria-hidden="true" />
          <span>{t.excel.file.jsonLoadError}</span>
        </div>
        <Button type="button" variant="outline" size="sm" onclick={handleRetry}>
          <RotateCw class="size-3.5" aria-hidden="true" />
          <span>{t.excel.file.jsonRetry}</span>
        </Button>
      </div>
    {:else if activeContent !== null && projection.rowCount === 0}
      <div class="flex flex-1 flex-col items-center justify-center gap-2 p-8 text-center">
        {#if isQueryActive}
          <h2 class="text-sm font-semibold text-foreground">{t.excel.file.jsonEmptyFilterTitle}</h2>
          <p class="max-w-md text-xs text-muted-foreground">{t.excel.file.jsonEmptyFilterBody}</p>
          <Button type="button" variant="outline" size="sm" onclick={clearFind}>
            {t.excel.file.filterClear}
          </Button>
        {:else}
          <p class="max-w-md text-xs text-muted-foreground">{t.excel.file.emptyTableBody}</p>
        {/if}
      </div>
    {:else if activeContent !== null}
      <div
        {@attach attachViewport}
        {@attach syncPendingScroll}
        onscroll={handleViewportScroll}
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
                  <span>
                    {formatMessage(t.excel.file.jsonHiddenLinesGap, {
                      count: formatCount(-rawEntry),
                    })}
                  </span>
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
                {const isTarget = $derived(highlightLine === lineNo)}
                {const inlineAnn = $derived(
                  showAnnotations &&
                    ann !== null &&
                    shouldInlineAnnotation(ann.text, ann.secondaryText, hasSecondary),
                )}
                {const indentEnd = $derived(parsed.indent.length)}
                {const keyEnd = $derived(
                  indentEnd + (parsed.keyToken !== null ? parsed.keyToken.length : 0),
                )}
                {const colonEnd = $derived(keyEnd + parsed.colon.length)}
                {const valEnd = $derived(colonEnd + parsed.valueToken.length)}
                <div
                  data-row-index={rowIdx}
                  {@attach attachObservedRow}
                  class={cn(
                    "flex flex-col border-l-2 transition-colors",
                    isTarget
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
                      onclick={() => handleLineNumberClick(lineNo)}
                      title={effectiveFilterMode === "lines"
                        ? t.excel.file.jsonRevealInContext
                        : undefined}
                      class={cn(
                        "w-14 shrink-0 text-right text-[0.6875rem] tabular-nums select-none focus-visible:rounded-sm focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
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
                        "",
                      )}{#if parsed.keyToken !== null}{@render highlightedToken(
                          parsed.keyToken,
                          indentEnd,
                          lineSpans,
                          "text-code-key",
                        )}{@render highlightedToken(
                          parsed.colon,
                          keyEnd,
                          lineSpans,
                          "text-muted-foreground",
                        )}{/if}{#if ann !== null}<button
                          type="button"
                          onclick={() => onOpenHistory(ann.key)}
                          title={formatMessage(t.excel.file.jsonOpenHashHistory, { hash: ann.key })}
                          class="rounded-sm bg-accent/70 px-0.5 font-mono font-medium text-accent-foreground underline decoration-primary/40 underline-offset-2 transition-colors hover:bg-accent hover:text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring"
                        >
                          {@render highlightedToken(parsed.valueToken, colonEnd, lineSpans, "")}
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
                          {#if hasSecondary && secondaryLocale !== null}
                            <span class="inline-flex items-baseline gap-1">
                              <span
                                lang="en"
                                class="font-mono text-[0.6875rem] font-medium text-muted-foreground/80"
                              >
                                {meta.locale}
                              </span>
                              {@render inlineAnnotationValue(
                                ann.text,
                                primaryLang,
                                meta.locale,
                                "text-foreground",
                                false,
                              )}
                            </span>
                            <span class="text-border" aria-hidden="true">|</span>
                            <span class="inline-flex items-baseline gap-1">
                              <span
                                lang="en"
                                class="font-mono text-[0.6875rem] font-medium text-muted-foreground/80"
                              >
                                {secondaryLocale}
                              </span>
                              {@render inlineAnnotationValue(
                                ann.secondaryText,
                                secondaryLang,
                                secondaryLocale,
                                "text-muted-foreground",
                                isSecondaryAnnLoading,
                              )}
                            </span>
                          {:else}
                            {@render inlineAnnotationValue(
                              ann.text,
                              primaryLang,
                              meta.locale,
                              "text-foreground",
                              false,
                            )}
                          {/if}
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
                      {#if hasSecondary && secondaryLocale !== null}
                        <div class="grid gap-1.5 md:grid-cols-2 md:gap-3">
                          <div class="flex min-w-0 flex-col gap-0.5">
                            <span
                              lang="en"
                              class="font-mono text-[0.6875rem] font-medium text-muted-foreground"
                            >
                              {meta.locale}
                            </span>
                            {@render blockAnnotationValue(
                              ann.text,
                              primaryLang,
                              meta.locale,
                              false,
                            )}
                          </div>
                          <div
                            class="flex min-w-0 flex-col gap-0.5 border-t border-border-subtle pt-1.5 md:border-t-0 md:border-l md:pt-0 md:pl-3"
                          >
                            <span
                              lang="en"
                              class="font-mono text-[0.6875rem] font-medium text-muted-foreground"
                            >
                              {secondaryLocale}
                            </span>
                            {@render blockAnnotationValue(
                              ann.secondaryText,
                              secondaryLang,
                              secondaryLocale,
                              isSecondaryAnnLoading,
                            )}
                          </div>
                        </div>
                      {:else}
                        {@render blockAnnotationValue(ann.text, primaryLang, meta.locale, false)}
                      {/if}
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
    onclose={handleDialogClose}
    aria-label={formatMessage(t.excel.file.jsonDialogLabel, { filename })}
    class="fixed inset-0 m-auto h-[calc(100dvh-1rem)] max-h-none w-[calc(100vw-1rem)] max-w-none overflow-hidden rounded-xl border border-border bg-card p-0 text-foreground shadow-2xl sm:h-[calc(100dvh-2rem)] sm:w-[calc(100vw-2rem)]"
  >
    {#if isExpanded}
      {@render viewerCard(true)}
    {/if}
  </dialog>
</div>
