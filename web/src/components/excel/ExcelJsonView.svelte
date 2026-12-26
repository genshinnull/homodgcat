<script lang="ts">
  import ArrowDown from "@lucide/svelte/icons/arrow-down";
  import ArrowUp from "@lucide/svelte/icons/arrow-up";
  import CircleX from "@lucide/svelte/icons/circle-x";
  import LayoutList from "@lucide/svelte/icons/layout-list";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import Maximize2 from "@lucide/svelte/icons/maximize-2";
  import MessageSquareText from "@lucide/svelte/icons/message-square-text";
  import Minimize2 from "@lucide/svelte/icons/minimize-2";
  import RotateCw from "@lucide/svelte/icons/rotate-cw";
  import Search from "@lucide/svelte/icons/search";
  import X from "@lucide/svelte/icons/x";
  import { onDestroy, untrack, type Component } from "svelte";
  import type { Attachment } from "svelte/attachments";

  import { jumpBar } from "@/components/excel/ExcelFileHeader.svelte";
  import { AppLink, ErrorAlert, SegmentedToggle, StatusBadge } from "@/components/shared";
  import { DebouncedAbort } from "@/components/shared/combobox.svelte.ts";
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
  import { AsyncResource } from "@/lib/ui.svelte.ts";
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

  interface ResolvedAnn {
    readonly key: string;
    readonly text: string | null;
    readonly secondaryText: string | null;
  }

  type ScrollAlign = "start" | "center" | "nearest";
  type IconComp = Component<{ class?: string; "aria-hidden"?: "true" | boolean }>;

  let p: Props = $props();
  const f = $derived(i18n.t.excel.file);
  const qs = $derived(p.state);
  const reqBase = $derived({ shortSha: p.shortSha, channel: qs.channel, filename: p.filename });
  const priLang = $derived(p.meta.locale === "CHS" ? "zh-Hans" : "en");
  const secLocale = $derived(p.meta.secondary_locale ?? qs.secondary_locale ?? null);
  const secLang = $derived(secLocale === "CHS" ? "zh-Hans" : "en");
  const hasSec = $derived(secLocale !== null);
  const hasHashes = $derived((p.meta.hash_count ?? 0) > 0);
  const contentKey = $derived(`${p.shortSha}:${qs.channel}:${p.filename}`);
  const priAnnKey = $derived(hasHashes ? `${contentKey}:${qs.locale}` : null);
  const secAnnKey = $derived(hasHashes && secLocale !== null ? `${contentKey}:${secLocale}` : null);

  const contentRes = new AsyncResource<ExcelContentCacheEntry>();
  const priAnnRes = new AsyncResource<ExcelLocaleAnnotations>();
  const secAnnRes = new AsyncResource<ExcelLocaleAnnotations>();
  const searchTimer = new DebouncedAbort();
  const urlTimer = new DebouncedAbort();
  const measureBatch = new RowMeasureBatch();

  let showAnn = $state(true);
  let isExpanded = $derived.by(() => (void contentKey, false));
  let findInput = $derived.by(() => (void contentKey, qs.q));
  let committedQ = $derived.by(() => (void contentKey, qs.q));
  let cs = $derived.by(() => (void contentKey, qs.cs));
  let regex = $derived.by(() => (void contentKey, qs.regex));
  let filterMode = $derived.by<ExcelJsonFilterMode>(() => (void contentKey, "all"));
  let activeMatchIdx = $derived.by(() => (void contentKey, -1));
  let hlLine = $derived.by<number | null>(() => (void contentKey, qs.line));
  let activeRecId = $derived.by<string | null>(() => (void contentKey, qs.record));
  let jumpInput = $derived.by(
    () => (
      void contentKey,
      qs.record !== null ? `#${qs.record}` : qs.line !== null ? `L${qs.line}` : ""
    ),
  );
  let clientError = $derived.by<string | null>(() => (void contentKey, null));

  let scrollTop = $state(0);
  let vpH = $state(520);
  let vpW = $state(960);
  let hRev = $state(0);
  let scrollSeq = $state(0);

  let vpEl: HTMLDivElement | null = null;
  let findEl: HTMLInputElement | null = null;
  let expandBtnEl: HTMLButtonElement | null = null;
  let pendingScroll: { idx: number; align: ScrollAlign } | null = null;
  let savedAnchorRow: number | null = null;
  let prevModel: VirtualHeightModel | null = null;
  let prevProj: ExcelDisplayProjection | null = null;
  let initSig: string | null = null;
  let pendingRecRetry = false;
  let lastCompEnd: number | null = null;
  let measureRaf: number | null = null;
  let rowObs: ResizeObserver | null = null;

  const activeContent = $derived(
    contentRes.isLoaded(contentKey)
      ? contentRes.data
      : getCachedExcelContent(p.shortSha, qs.channel, p.filename),
  );
  const getAnn = (
    res: AsyncResource<ExcelLocaleAnnotations>,
    key: string | null,
    loc: Locale | null,
  ) =>
    key === null || loc === null
      ? null
      : res.isLoaded(key)
        ? res.data
        : getCachedExcelAnnotations(p.shortSha, qs.channel, p.filename, loc);
  const priAnn = $derived(getAnn(priAnnRes, priAnnKey, qs.locale));
  const secAnn = $derived(getAnn(secAnnRes, secAnnKey, secLocale));
  const isContentErr = $derived(activeContent === null && contentRes.isError(contentKey));
  const isContentLoading = $derived(activeContent === null && !isContentErr);
  const annPending = (
    res: AsyncResource<ExcelLocaleAnnotations>,
    key: string | null,
    val: ExcelLocaleAnnotations | null,
  ) => hasHashes && showAnn && key !== null && val === null && !res.isError(key);
  const isSecAnnLoading = $derived(annPending(secAnnRes, secAnnKey, secAnn));
  const isAnnLoading = $derived(annPending(priAnnRes, priAnnKey, priAnn) || isSecAnnLoading);
  const isAnnErr = $derived(
    hasHashes &&
      showAnn &&
      ((priAnnKey !== null && priAnnRes.isError(priAnnKey)) ||
        (secAnnKey !== null && secAnnRes.isError(secAnnKey))),
  );

  const searchRes = $derived<ExcelJsonSearchResult | null>(
    activeContent !== null && committedQ.length > 0
      ? searchExcelJson(activeContent.index, committedQ, { caseSensitive: cs, regex })
      : null,
  );
  const searchErr = $derived(searchRes?.error ?? null);
  const queryActive = $derived(committedQ.length > 0 && searchErr === null);
  const hasMatches = $derived(queryActive && (searchRes?.totalMatches ?? 0) > 0);
  const effMode = $derived<ExcelJsonFilterMode>(queryActive ? filterMode : "all");
  const proj = $derived<ExcelDisplayProjection>(
    activeContent === null
      ? { mode: "all", rowCount: 0, rows: null }
      : buildDisplayProjection(activeContent.index, searchRes, effMode),
  );

  const countLines = (text: string | null, cols: number): number =>
    text === null
      ? 1
      : text.split("\n").reduce((sum, seg) => sum + Math.max(1, Math.ceil(seg.length / cols)), 0);

  function annAt(lineNo: number): ResolvedAnn | null {
    if (!hasHashes || priAnn === null) return null;
    const pri = lookupAnnotationAtLine(priAnn, lineNo);
    if (pri === null) return null;
    const sec = hasSec && secAnn !== null ? lookupAnnotationAtLine(secAnn, lineNo) : null;
    return { key: pri.key, text: pri.text, secondaryText: sec?.text ?? null };
  }

  const heightModel = $derived.by<VirtualHeightModel>(() => {
    const count = proj.rowCount;
    const model = new VirtualHeightModel(count, 20);
    if (count === 0) return model;
    const est = (rowIdx: number, lineNo: number): void => {
      const ann = annAt(lineNo);
      if (ann === null) return;
      if (shouldInlineAnnotation(ann.text, ann.secondaryText, hasSec))
        return model.setEstimatedHeight(rowIdx, 24);
      const lines = hasSec
        ? Math.max(countLines(ann.text, 56), countLines(ann.secondaryText, 44))
        : countLines(ann.text, 56);
      model.setEstimatedHeight(rowIdx, (hasSec ? 62 : 42) + Math.min(28, lines) * 17);
    };
    const rows = proj.rows;
    if (rows !== null) {
      for (let r = 0; r < count; r += 1) {
        const v = rows[r] ?? -1;
        if (v < 0) model.setEstimatedHeight(r, 28);
        else if (showAnn && priAnn !== null) est(r, v + 1);
      }
    } else if (showAnn && priAnn !== null) {
      for (const ln of priAnn.lines) if (ln >= 1 && ln <= count) est(ln - 1, ln);
    }
    return model;
  });

  const vpRange = $derived.by(
    () => (void hRev, heightModel.computeViewportRange(scrollTop, vpH, 18)),
  );
  const visibleRows = $derived<readonly number[]>(
    vpRange.endIndex < vpRange.startIndex
      ? []
      : Array.from(
          { length: vpRange.endIndex - vpRange.startIndex + 1 },
          (_, i) => vpRange.startIndex + i,
        ),
  );
  const combinedErr = $derived(clientError ?? p.error);
  const totalLines = $derived(activeContent?.index.lineCount ?? p.meta.total_lines);
  const matchCounter = $derived(
    !queryActive || searchRes === null
      ? ""
      : searchRes.totalMatches === 0
        ? f.jsonNoMatches
        : i18n.fmt(searchRes.matchesCapped ? f.jsonMatchCounterCapped : f.jsonMatchCounter, {
            current: i18n.num(activeMatchIdx >= 0 ? activeMatchIdx + 1 : 0),
            total: i18n.num(searchRes.totalMatches),
          }),
  );
  const modeOpts = $derived(
    searchRes === null
      ? []
      : [
          { value: "all" as const, label: f.jsonModeAll },
          {
            value: "records" as const,
            label: i18n.count(f.jsonModeRecords, searchRes.matchedRecordCount),
          },
          {
            value: "lines" as const,
            label: i18n.count(f.jsonModeLines, searchRes.uniqueMatchedLines.length),
          },
        ],
  );

  onDestroy(() => {
    searchTimer.cancel();
    urlTimer.cancel();
    contentRes.dispose();
    priAnnRes.dispose();
    secAnnRes.dispose();
    if (measureRaf !== null && typeof window !== "undefined")
      window.cancelAnimationFrame(measureRaf);
    rowObs?.disconnect();
    rowObs = null;
    measureBatch.clear();
  });

  const clearCache = () => {
    heightModel.clearMeasurements();
    measureBatch.clear();
  };
  const raf = (fn: () => void): (() => void) | undefined => {
    if (typeof window === "undefined") return undefined;
    const id = window.requestAnimationFrame(fn);
    return () => window.cancelAnimationFrame(id);
  };
  const setScroll = (node: HTMLDivElement, y: number) => {
    node.scrollTop = y;
    scrollTop = y;
  };
  const applyScroll = (
    node: HTMLDivElement,
    model: VirtualHeightModel,
    idx: number,
    align: ScrollAlign,
  ) =>
    setScroll(
      node,
      model.computeScrollTopForRow(
        idx,
        Math.max(1, node.clientHeight || vpH),
        align,
        node.scrollTop,
      ),
    );
  const queueScroll = (idx: number, align: ScrollAlign = "center") => {
    pendingScroll = { idx, align };
    scrollSeq += 1;
  };
  const setHl = (line: number | null) => {
    hlLine = line;
    p.onHighlightLineChange?.(line);
  };
  const matchIdxAt = (res: ExcelJsonSearchResult, line0: number) =>
    Math.max(
      0,
      res.matchLines.findIndex((ln) => ln >= line0),
    );
  const visibleLine0 = () => {
    if (proj.rows === null) return vpRange.visibleStart;
    for (let r = vpRange.visibleStart; r < proj.rowCount; r += 1) {
      if ((proj.rows[r] ?? -1) >= 0) return proj.rows[r]!;
    }
    return 0;
  };

  function syncUrlNow(): void {
    urlTimer.cancel();
    if (typeof window === "undefined") return;
    const patch = {
      q: committedQ,
      cs,
      regex,
      line: activeRecId === null ? hlLine : null,
      record: activeRecId,
    };
    replaceInertiaUrlState(
      buildExcelFileUrl(p.filename, {
        channel: qs.channel,
        locale: qs.locale,
        secondaryLocale: qs.secondary_locale,
        view: "json",
        ...patch,
      }),
      { ...qs, ...patch },
    );
  }
  const scheduleUrl = () => {
    if (typeof window !== "undefined") urlTimer.schedule(syncUrlNow, 180);
  };

  function scrollToLine(
    lineNo: number,
    opts: { immediate?: boolean; align?: ScrollAlign; forceExit?: boolean } = {},
  ): void {
    if (activeContent === null || activeContent.index.lineCount === 0) return;
    const align = opts.align ?? "center";
    const line0 = Math.max(0, Math.min(activeContent.index.lineCount - 1, lineNo - 1));
    const rowIdx = opts.forceExit && filterMode !== "all" ? -1 : findDisplayRowForLine(proj, line0);
    if (rowIdx !== -1 && rowIdx < heightModel.count) {
      if (opts.immediate !== false && vpEl !== null) {
        applyScroll(vpEl, heightModel, rowIdx, align);
        pendingScroll = null;
      } else queueScroll(rowIdx, align);
    } else if (filterMode !== "all") {
      filterMode = "all";
      queueScroll(line0, align);
    }
  }

  function focusMatch(res: ExcelJsonSearchResult, idx: number, immediate: boolean): void {
    activeMatchIdx = idx;
    const lineNo = (res.matchLines[idx] ?? 0) + 1;
    activeRecId = null;
    setHl(lineNo);
    scrollToLine(lineNo, { immediate });
  }

  function jumpToLine(
    lineNo: number,
    recId: string | null = null,
    forceExit = false,
    syncUrl = true,
  ): void {
    if (activeContent === null || activeContent.index.lineCount === 0) return;
    const clamped = Math.max(1, Math.min(activeContent.index.lineCount, lineNo));
    clientError = null;
    activeRecId = recId;
    setHl(clamped);
    scrollToLine(clamped, { forceExit });
    if (syncUrl) syncUrlNow();
  }

  const landLine = (ln: number): void => {
    clientError = null;
    setHl(ln);
    if (hasMatches && searchRes !== null) activeMatchIdx = matchIdxAt(searchRes, ln - 1);
    scrollToLine(ln);
  };

  function resolveRecord(
    content: ExcelContentCacheEntry,
    recordId: string,
    ann: ExcelLocaleAnnotations | null,
    opts: { canWait?: boolean; syncUrl?: boolean } = {},
  ): void {
    const line = resolveRecordStartLine(content.index, recordId, ann?.lines ?? null);
    if (line !== null) {
      if (opts.syncUrl) jumpToLine(line, recordId);
      else landLine(line);
    } else if (opts.canWait) pendingRecRetry = true;
    else clientError = i18n.fmt(f.jsonRecordNotFound, { record: recordId, filename: p.filename });
  }

  function commitQuery(nextQ: string, autoJump: boolean, immediateUrl = false): void {
    searchTimer.cancel();
    const startLine = hlLine !== null ? hlLine - 1 : visibleLine0();
    committedQ = nextQ;
    p.onSearchStateChange?.(committedQ, cs, regex);
    const sync = immediateUrl ? syncUrlNow : scheduleUrl;
    if (!nextQ) {
      activeMatchIdx = -1;
      filterMode = "all";
      if (vpEl === null) scrollTop = 0;
      return sync();
    }
    if (!hasMatches || searchRes === null) {
      activeMatchIdx = -1;
      return sync();
    }
    if (autoJump) focusMatch(searchRes, matchIdxAt(searchRes, startLine), false);
    else activeMatchIdx = 0;
    sync();
  }

  const flushSearch = (): boolean => {
    searchTimer.cancel();
    if (committedQ === findInput) return false;
    commitQuery(findInput, false);
    return true;
  };
  const clearFind = () => {
    findInput = "";
    commitQuery("", false, true);
  };
  const toggleOpt = (which: "cs" | "regex") => {
    if (which === "cs") cs = !cs;
    else regex = !regex;
    commitQuery(findInput, findInput.length > 0, true);
  };

  function stepMatch(delta: 1 | -1): void {
    const changed = flushSearch();
    if (!hasMatches || searchRes === null) return;
    const total = searchRes.totalMatches;
    const next =
      activeMatchIdx < 0 ? (delta > 0 ? 0 : total - 1) : (activeMatchIdx + delta + total) % total;
    focusMatch(searchRes, next, !changed);
    syncUrlNow();
  }

  function setFilterMode(next: ExcelJsonFilterMode): void {
    if (filterMode === next) return;
    filterMode = next;
    const line0 =
      hasMatches && searchRes !== null && activeMatchIdx >= 0
        ? (searchRes.matchLines[activeMatchIdx] ?? -1)
        : -1;
    if (activeContent !== null && line0 >= 0)
      return queueScroll(Math.max(0, findDisplayRowForLine(proj, line0)), "center");
    scrollTop = 0;
    if (vpEl !== null) vpEl.scrollTop = 0;
  }

  function onFindKeydown(e: KeyboardEvent): void {
    if (e.key === "Enter") {
      e.preventDefault();
      if (e.isComposing || (lastCompEnd !== null && Math.abs(e.timeStamp - lastCompEnd) < 50))
        return;
      if (flushSearch()) {
        if (hasMatches && searchRes !== null)
          focusMatch(searchRes, e.shiftKey ? searchRes.totalMatches - 1 : 0, false);
        syncUrlNow();
      } else stepMatch(e.shiftKey ? -1 : 1);
    } else if (e.key === "Escape") {
      if (findInput.length > 0) {
        e.preventDefault();
        e.stopPropagation();
        clearFind();
      } else if (!isExpanded) findEl?.blur();
    }
  }

  function submitJump(e: SubmitEvent): void {
    e.preventDefault();
    if (activeContent === null) return;
    const target = parseJumpInput(jumpInput, { defaultBare: "line" });
    if (target === null) return;
    if (target.kind === "line") jumpToLine(target.line);
    else resolveRecord(activeContent, target.recordId, priAnn, { syncUrl: true });
  }

  function setExpanded(next: boolean): void {
    if (isExpanded === next) return;
    savedAnchorRow = vpRange.visibleStart;
    clearCache();
    isExpanded = next;
    p.onExpandedChange?.(next);
    if (!next) raf(() => expandBtnEl?.focus());
  }

  function flushHeights(): void {
    measureRaf = null;
    const range = vpRange;
    const { changed, anchorDelta } = measureBatch.flush(heightModel, range.visibleStart);
    if (!changed) return;
    if ((anchorDelta !== 0 || heightModel.isScaled) && vpEl !== null && vpEl.scrollTop > 0) {
      const nextPhys = heightModel.logicalToPhysicalScroll(
        Math.max(0, range.logicalScrollTop + anchorDelta),
        Math.max(1, vpEl.clientHeight || vpH),
      );
      if (Math.abs(nextPhys - vpEl.scrollTop) >= 0.5) setScroll(vpEl, nextPhys);
    }
    hRev += 1;
  }

  const observeRow: Attachment<HTMLElement> = (node) => {
    if (typeof ResizeObserver === "undefined") return;
    rowObs ??= new ResizeObserver((entries) => {
      let queued = false;
      const model = heightModel;
      for (const entry of entries) {
        const idx = Number.parseInt((entry.target as HTMLElement).dataset.rowIndex ?? "", 10);
        const h = entry.borderBoxSize?.[0]?.blockSize ?? entry.contentRect.height;
        if (Number.isFinite(idx) && h > 0) {
          measureBatch.record(model, idx, h);
          queued = true;
        }
      }
      if (queued && measureRaf === null && typeof window !== "undefined") {
        measureRaf = window.requestAnimationFrame(flushHeights);
      }
    });
    rowObs.observe(node);
    return () => rowObs?.unobserve(node);
  };

  const bindEl =
    <E extends HTMLElement>(get: () => E | null, set: (el: E | null) => void): Attachment<E> =>
    (node) => {
      set(node);
      return () => {
        if (get() === node) set(null);
      };
    };

  const attachContent = contentRes.attach(() =>
    getCachedExcelContent(p.shortSha, qs.channel, p.filename) !== null
      ? null
      : { key: contentKey, fetch: (sig) => fetchExcelContent(reqBase, sig) },
  );
  const makeAnnAttach = (res: AsyncResource<ExcelLocaleAnnotations>, getLoc: () => Locale | null) =>
    res.attach(() => {
      const loc = hasHashes && showAnn ? getLoc() : null;
      if (
        loc === null ||
        getCachedExcelAnnotations(p.shortSha, qs.channel, p.filename, loc) !== null
      )
        return null;
      return {
        key: `${contentKey}:${loc}`,
        fetch: (sig) => fetchExcelAnnotations({ ...reqBase, locale: loc }, sig),
      };
    });
  const attachPriAnn = makeAnnAttach(priAnnRes, () => qs.locale);
  const attachSecAnn = makeAnnAttach(secAnnRes, () => secLocale);

  const syncInitTarget: Attachment<HTMLElement> = () => {
    const content = activeContent;
    const ann = priAnn;
    const failed = priAnnKey !== null && priAnnRes.isError(priAnnKey);
    if (content === null) return;
    if (pendingRecRetry && qs.record !== null && (ann !== null || failed)) {
      pendingRecRetry = false;
      return untrack(() => resolveRecord(content, qs.record!, ann));
    }
    const sig = `${content.key}|${qs.line ?? ""}|${qs.record ?? ""}|${qs.q}|${qs.cs ? 1 : 0}|${qs.regex ? 1 : 0}`;
    if (initSig === sig) return;
    initSig = sig;
    untrack(() => {
      if (qs.record !== null)
        resolveRecord(content, qs.record, ann, { canWait: hasHashes && ann === null && !failed });
      else if (qs.line !== null) landLine(Math.max(1, Math.min(content.index.lineCount, qs.line)));
      else if (hasMatches && searchRes !== null) focusMatch(searchRes, 0, true);
    });
  };

  const attachViewport: Attachment<HTMLDivElement> = (node) => {
    vpEl = node;
    if (node.clientHeight > 0) vpH = node.clientHeight;
    if (node.clientWidth > 0) vpW = node.clientWidth;
    if (pendingScroll === null && savedAnchorRow === null) scrollTop = node.scrollTop;
    let obs: ResizeObserver | null = null;
    if (typeof ResizeObserver !== "undefined") {
      obs = new ResizeObserver((entries) => {
        const rect = entries[0]?.contentRect;
        if (!rect) return;
        if (rect.height > 0) vpH = rect.height;
        if (rect.width > 0) {
          const prevW = vpW;
          vpW = rect.width;
          if (Math.abs(rect.width - prevW) >= 24) {
            clearCache();
            hRev += 1;
          }
        }
      });
      obs.observe(node);
    }
    const cancelRaf = raf(() => {
      if (vpEl !== node) return;
      if (pendingScroll !== null) {
        applyScroll(node, heightModel, pendingScroll.idx, pendingScroll.align);
        pendingScroll = null;
      } else if (savedAnchorRow !== null) {
        applyScroll(node, heightModel, savedAnchorRow, "start");
        savedAnchorRow = null;
      } else scrollTop = node.scrollTop;
    });
    return () => {
      cancelRaf?.();
      obs?.disconnect();
      if (vpEl === node) vpEl = prevModel = prevProj = null;
    };
  };

  const syncPendingScroll: Attachment<HTMLDivElement> = (node) => {
    const model = heightModel;
    const curProj = proj;
    void scrollSeq;
    const oldModel = prevModel;
    const sameProj = prevProj === curProj && oldModel !== null && oldModel !== model;
    prevModel = model;
    prevProj = curProj;
    if (pendingScroll !== null) {
      const target = pendingScroll;
      return raf(() => {
        if (vpEl !== node) return;
        applyScroll(node, model, target.idx, target.align);
        pendingScroll = null;
      });
    }
    if (sameProj && savedAnchorRow === null && node.scrollTop > 0) {
      const oldRange = oldModel.computeViewportRange(
        node.scrollTop,
        Math.max(1, node.clientHeight || vpH),
        0,
      );
      const hl = untrack(() => hlLine);
      const hlRow = hl !== null ? findDisplayRowForLine(curProj, hl - 1) : -1;
      const useHl = hlRow >= oldRange.visibleStart && hlRow <= oldRange.visibleEnd;
      const anchor = useHl ? hlRow : oldRange.visibleStart;
      const align: ScrollAlign = useHl ? "center" : "start";
      return raf(() => {
        if (vpEl === node && pendingScroll === null) applyScroll(node, model, anchor, align);
      });
    }
  };

  const syncExpandDialog: Attachment<HTMLDialogElement> = (d) => {
    if (isExpanded) {
      if (!d.open) d.showModal();
    } else if (d.open) d.close();
  };
  const retryAll = () => {
    if (isContentErr) contentRes.retry();
    if (priAnnKey !== null && priAnnRes.isError(priAnnKey)) priAnnRes.retry();
    if (secAnnKey !== null && secAnnRes.isError(secAnnKey)) secAnnRes.retry();
  };
</script>

<svelte:window
  onkeydown={(e) => {
    if (
      !(p.historyOpen ?? false) &&
      (e.metaKey || e.ctrlKey) &&
      !e.altKey &&
      e.key.toLowerCase() === "f"
    ) {
      e.preventDefault();
      findEl?.focus();
      findEl?.select();
    }
  }}
/>

{#snippet tok(text: string, col: number, spans: readonly LineMatchSpan[], cls = "")}
  {#if spans.length === 0}<span lang="en" class={cls}>{text}</span>{:else}{const segs = $derived(
      splitTokenWithHighlights(text, col, spans),
    )}<span lang="en" class={cls}>
      {#each segs as seg, i (i)}{#if seg.hit}<mark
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

{#snippet iconBtn(Icon: IconComp, label: string, onclick: () => void, disabled = false)}
  <button
    type="button"
    {disabled}
    {onclick}
    aria-label={label}
    title={label}
    data-variant="ghost"
    class="ui-icon-btn rounded-sm"
  >
    <Icon class="size-3.5" aria-hidden="true" />
  </button>
{/snippet}

{#snippet annContent(ann: ResolvedAnn, block: boolean)}
  {const sides = $derived(
    hasSec && secLocale !== null
      ? ([
          [p.meta.locale, priLang, ann.text, false, false],
          [secLocale, secLang, ann.secondaryText, isSecAnnLoading, true],
        ] as const)
      : ([[p.meta.locale, priLang, ann.text, false, false]] as const),
  )}
  {#snippet val(
    txt: string | null | undefined,
    lang: string,
    loc: string,
    loading: boolean,
    isSec: boolean,
  )}
    {#if txt != null}
      {#if block}<div
          {lang}
          class="text-xs leading-snug break-words whitespace-pre-wrap text-foreground"
        >
          {txt}
        </div>{:else}<span {lang} class={isSec ? "text-muted-foreground" : "text-foreground"}>
          {txt}
        </span>{/if}
    {:else if loading}
      <span
        lang={i18n.lang}
        class={cn(
          "inline-flex items-center gap-1 text-muted-foreground italic",
          block && "text-xs",
        )}
      >
        <LoaderCircle class="size-3 animate-spin" aria-hidden="true" /><span>
          {i18n.fmt(f.jsonLoadingLocale, { locale: loc })}
        </span>
      </span>
    {:else}
      <span lang={i18n.lang} class={cn("text-muted-foreground italic", block && "text-xs")}>
        {i18n.fmt(f.unresolvedHash, { locale: loc })}
      </span>
    {/if}
  {/snippet}
  <div class={block && sides.length > 1 ? "grid gap-1.5 md:grid-cols-2 md:gap-3" : "contents"}>
    {#each sides as [loc, lang, txt, loading, isSec] (loc)}
      {#if block && sides.length > 1}
        <div
          class={cn(
            "flex min-w-0 flex-col gap-0.5",
            isSec &&
              "border-t border-border-subtle pt-1.5 md:border-t-0 md:border-l md:pt-0 md:pl-3",
          )}
        >
          <span lang="en" class="ui-meta-xs font-medium">{loc}</span>
          {@render val(txt, lang, loc, loading, isSec)}
        </div>
      {:else if sides.length > 1}
        {#if isSec}<span class="text-border" aria-hidden="true">|</span>{/if}
        <span class="inline-flex items-baseline gap-1">
          <span lang="en" class="ui-meta-xs font-medium text-muted-foreground/80">{loc}</span>
          {@render val(txt, lang, loc, loading, isSec)}
        </span>
      {:else}
        {@render val(txt, lang, loc, loading, false)}
      {/if}
    {/each}
  </div>
{/snippet}

{#snippet jsonRow(rowIdx: number, expandedMode: boolean)}
  {const rawEntry = $derived(proj.rows === null ? rowIdx : (proj.rows[rowIdx] ?? -1))}
  {#if rawEntry < 0}
    <div
      data-row-index={rowIdx}
      {@attach observeRow}
      class="ui-meta-xs flex items-center gap-2 border-y border-border-subtle bg-surface-subtle/80 px-3 py-1.5 select-none"
    >
      <span>⋯</span><span>{i18n.count(f.jsonHiddenLinesGap, -rawEntry)}</span>
    </div>
  {:else if activeContent !== null}
    {const lineNo = $derived(rawEntry + 1)}
    {const rawLine = $derived(getExcelLine(activeContent.index, rawEntry))}
    {const parsed = $derived(parseCanonicalJsonLine(rawLine))}
    {const spans = $derived(
      queryActive ? getLineMatchSpans(rawLine, rawEntry, searchRes, activeMatchIdx) : [],
    )}
    {const ann = $derived(annAt(lineNo))}
    {const inlineAnn = $derived(
      showAnn && ann !== null && shouldInlineAnnotation(ann.text, ann.secondaryText, hasSec),
    )}
    {const iEnd = $derived(parsed.indent.length)}
    {const cEnd = $derived(iEnd + (parsed.keyToken?.length ?? 0) + parsed.colon.length)}
    {const preToks = $derived(
      parsed.keyToken !== null
        ? ([
            [parsed.indent, 0, ""],
            [parsed.keyToken, iEnd, "text-code-key"],
            [parsed.colon, iEnd + parsed.keyToken.length, "text-muted-foreground"],
          ] as const)
        : ([[parsed.indent, 0, ""]] as const),
    )}
    <div
      data-row-index={rowIdx}
      {@attach observeRow}
      class={cn(
        "flex flex-col border-l-2 transition-colors",
        hlLine === lineNo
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
          onclick={() => jumpToLine(lineNo, null, effMode === "lines")}
          title={effMode === "lines" ? f.jsonRevealInContext : undefined}
          class={cn(
            "w-14 shrink-0 text-right text-[0.6875rem] tabular-nums select-none focus-visible:rounded-sm",
            effMode === "lines"
              ? "font-medium text-primary hover:underline"
              : "text-muted-foreground/65 hover:text-primary",
          )}
        >
          {lineNo}
        </button>
        <div class="min-w-0 flex-1 whitespace-pre">
          {#each preToks as [t, c, cls], ti (ti)}{@render tok(
              t,
              c,
              spans,
              cls,
            )}{/each}{#if ann !== null}<button
              type="button"
              onclick={() => p.onOpenHistory(ann.key)}
              title={i18n.fmt(f.jsonOpenHashHistory, { hash: ann.key })}
              class="rounded-sm bg-accent/70 px-0.5 font-mono font-medium text-accent-foreground underline decoration-primary/40 underline-offset-2 transition-colors hover:bg-accent hover:text-primary"
            >
              {@render tok(parsed.valueToken, cEnd, spans)}
            </button>{:else}{@render tok(
              parsed.valueToken,
              cEnd,
              spans,
              valueColorClass(parsed.valueKind),
            )}{/if}{@render tok(
            parsed.trailingComma,
            cEnd + parsed.valueToken.length,
            spans,
            "text-muted-foreground",
          )}{#if inlineAnn && ann !== null}<span
              class="ui-panel-subtle ml-2.5 inline-flex items-baseline gap-x-1.5 rounded-md px-2 py-0.5 align-baseline font-sans text-xs leading-snug whitespace-nowrap"
            >
              {@render annContent(ann, false)}
            </span>{/if}
        </div>
      </div>

      {#if showAnn && ann !== null && !inlineAnn}
        <div
          class={cn(
            "ui-panel-subtle mr-3 mb-1 ml-16 rounded-md px-2.5 py-1.5",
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
{/snippet}

{#snippet toolbar(expandedMode: boolean)}
  <div class="flex shrink-0 flex-col gap-2 border-b border-border bg-card px-2.5 py-2">
    <div class="flex flex-wrap items-center gap-2">
      <div
        class={cn(
          "flex h-8 min-w-0 flex-1 basis-56 items-center gap-1 rounded-lg border bg-surface-subtle px-2 transition-colors focus-within:border-ring focus-within:ring-2 focus-within:ring-ring/30",
          searchErr !== null ? "border-diff-del-border" : "border-border",
        )}
      >
        <Search class="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
        <label for={expandedMode ? "excel-json-find-expanded" : "excel-json-find"} class="sr-only">
          {f.jsonFindLabel}
        </label>
        <input
          id={expandedMode ? "excel-json-find-expanded" : "excel-json-find"}
          {@attach bindEl(
            () => findEl,
            (el) => (findEl = el),
          )}
          type="text"
          value={findInput}
          oninput={(e) => {
            findInput = e.currentTarget.value;
            p.onSearchStateChange?.(findInput, cs, regex);
            const q = findInput;
            searchTimer.schedule(() => commitQuery(q, true), 110);
          }}
          onkeydown={onFindKeydown}
          oncompositionend={(ev) => (lastCompEnd = ev.timeStamp)}
          placeholder={f.jsonFindPlaceholder}
          aria-invalid={searchErr !== null ? "true" : undefined}
          aria-describedby={searchErr !== null ? "excel-json-regex-error" : undefined}
          spellcheck="false"
          autocomplete="off"
          class="h-full min-w-0 flex-1 bg-transparent font-mono text-base text-foreground placeholder:font-sans placeholder:text-xs placeholder:text-muted-foreground focus:outline-none md:text-xs"
        />
        {#if findInput.length > 0}{@render iconBtn(X, f.jsonFindClear, clearFind)}{/if}
        {#each [["cs", cs, f.jsonCaseSensitive, "Aa"], ["regex", regex, f.jsonRegex, ".*"]] as const as [opt, pressed, label, glyph] (opt)}
          <button
            type="button"
            aria-pressed={pressed}
            aria-label={label}
            title={label}
            data-size="xs"
            data-variant={pressed ? "primary" : "ghost"}
            onclick={() => toggleOpt(opt)}
            class="ui-btn min-w-6 rounded-sm font-mono font-semibold"
          >
            <span lang="en">{glyph}</span>
          </button>
        {/each}
        {#if queryActive && searchRes !== null}
          <span class="mx-0.5 h-4 w-px shrink-0 bg-border" aria-hidden="true"></span>
          <span
            aria-live="polite"
            class={cn(
              "ui-meta-xs shrink-0 px-1",
              searchRes.totalMatches === 0 && "text-diff-del-foreground",
            )}
          >
            {matchCounter}
          </span>
          {@render iconBtn(
            ArrowUp,
            f.jsonPrevMatch,
            () => stepMatch(-1),
            searchRes.totalMatches === 0,
          )}
          {@render iconBtn(
            ArrowDown,
            f.jsonNextMatch,
            () => stepMatch(1),
            searchRes.totalMatches === 0,
          )}
        {/if}
      </div>

      {@render jumpBar(
        jumpInput,
        f.jumpPlaceholderJson,
        (v) => (jumpInput = v),
        submitJump,
        activeContent === null,
      )}

      {#if hasHashes}
        <button
          type="button"
          aria-pressed={showAnn}
          data-variant={showAnn ? "primary" : "subtle"}
          onclick={() => (showAnn = !showAnn)}
          class={cn("ui-btn", !showAnn && "border-border")}
        >
          <MessageSquareText class="size-3.5" aria-hidden="true" /><span>
            {f.jsonAnnotationsToggle}
          </span>
        </button>
      {/if}

      <button
        {@attach expandedMode
          ? undefined
          : bindEl(
              () => expandBtnEl,
              (el) => (expandBtnEl = el),
            )}
        type="button"
        onclick={() => setExpanded(!expandedMode)}
        aria-label={expandedMode ? f.jsonExitExpand : f.jsonExpand}
        title={expandedMode ? f.jsonExitExpand : f.jsonExpand}
        data-variant="subtle"
        class="ui-btn border-border"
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
          <span lang="en" class="font-mono font-semibold text-foreground">{p.filename}</span>
          <span class="text-muted-foreground" aria-hidden="true">·</span>
        {/if}
        <span class="ui-meta">{i18n.fmt(f.jsonFullLoaded, { total: i18n.num(totalLines) })}</span>
        {#if isAnnLoading}
          <span class="inline-flex items-center gap-1 text-muted-foreground">
            <LoaderCircle class="size-3 animate-spin" aria-hidden="true" /><span>
              {f.jsonLoadingAnnotations}
            </span>
          </span>
        {:else if isAnnErr}
          <span class="inline-flex items-center gap-1.5 text-diff-del-foreground">
            <span>{f.jsonAnnotationsError}</span>
            <button type="button" onclick={retryAll} class="font-medium underline hover:opacity-80">
              {f.jsonRetry}
            </button>
          </span>
        {/if}
        {#if searchErr !== null}
          <span id="excel-json-regex-error" role="alert" class="font-mono text-diff-del-foreground">
            {searchErr}
          </span>
        {/if}
        {#if hlLine !== null}
          <StatusBadge
            tone="primary"
            mono
            class="border-primary/35 bg-accent py-0.5 text-xs text-accent-foreground"
          >
            {i18n.fmt(f.jumpedToLine, { line: i18n.num(hlLine) })}
          </StatusBadge>
          {#if !expandedMode}
            <AppLink
              href={buildExcelFileUrl(p.filename, {
                channel: qs.channel,
                locale: qs.locale,
                secondaryLocale: qs.secondary_locale,
                view: "records",
                line: hlLine,
              })}
              prefetch
              class="ui-link inline-flex items-center gap-1 font-medium text-primary"
            >
              <LayoutList class="size-3.5" aria-hidden="true" /><span>{f.jsonOpenRecordView}</span>
            </AppLink>
          {/if}
        {/if}
      </div>

      {#if queryActive && searchRes !== null}
        <SegmentedToggle
          options={modeOpts}
          value={effMode}
          onSelect={setFilterMode}
          ariaLabel={f.jsonModeAriaLabel}
          size="sm"
          class="h-auto"
          buttonClass="h-6 tabular-nums"
        />
      {/if}
    </div>
    {#if combinedErr !== null}<ErrorAlert compact message={combinedErr} />{/if}
  </div>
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
    {@render toolbar(expandedMode)}
    {#if isContentLoading || isContentErr || (activeContent !== null && proj.rowCount === 0)}
      <div class="flex flex-1 flex-col items-center justify-center gap-2.5 p-8 text-center">
        {#if isContentLoading}
          <LoaderCircle class="size-5 animate-spin text-primary" aria-hidden="true" />
          <span class="text-sm text-muted-foreground">{f.jsonLoadingContent}</span>
        {:else if isContentErr}
          <div class="flex items-center gap-2 text-sm text-diff-del-foreground">
            <CircleX class="size-4 shrink-0" aria-hidden="true" /><span>{f.jsonLoadError}</span>
          </div>
          <button type="button" onclick={retryAll} class="ui-btn">
            <RotateCw class="size-3.5" aria-hidden="true" /><span>{f.jsonRetry}</span>
          </button>
        {:else if queryActive}
          <h2 class="text-sm font-semibold text-foreground">{f.jsonEmptyFilterTitle}</h2>
          <p class="max-w-md text-xs text-muted-foreground">{f.jsonEmptyFilterBody}</p>
          <button type="button" onclick={clearFind} class="ui-btn">{f.filterClear}</button>
        {:else}
          <p class="max-w-md text-xs text-muted-foreground">{f.emptyTableBody}</p>
        {/if}
      </div>
    {:else if activeContent !== null}
      <div
        {@attach attachViewport}
        {@attach syncPendingScroll}
        onscroll={(e) => (scrollTop = e.currentTarget.scrollTop)}
        style:--vp-w={`${Math.max(240, Math.floor(vpW))}px`}
        class="relative min-h-0 flex-1 overflow-auto overscroll-contain py-1"
      >
        <div
          style:--spacer-h={`${vpRange.physicalHeight}px`}
          class="relative h-[var(--spacer-h)] min-w-full overflow-y-clip"
        >
          <div
            style:--list-y={`${vpRange.firstRowPhysicalTop}px`}
            class="absolute top-0 left-0 w-max min-w-full translate-y-[var(--list-y)]"
          >
            {#each visibleRows as rowIdx (rowIdx)}{@render jsonRow(rowIdx, expandedMode)}{/each}
          </div>
        </div>
      </div>
    {/if}
  </div>
{/snippet}

<div
  {@attach attachContent}
  {@attach attachPriAnn}
  {@attach attachSecAnn}
  {@attach syncInitTarget}
  class="flex flex-col gap-2.5"
>
  {#if !isExpanded}{@render viewerCard(false)}{/if}
  <dialog
    {@attach syncExpandDialog}
    onclose={() => setExpanded(false)}
    aria-label={i18n.fmt(f.jsonDialogLabel, { filename: p.filename })}
    class="fixed inset-0 m-auto h-[calc(100dvh-1rem)] max-h-none w-[calc(100vw-1rem)] max-w-none overflow-hidden rounded-xl border border-border bg-card p-0 text-foreground shadow-2xl sm:h-[calc(100dvh-2rem)] sm:w-[calc(100vw-2rem)]"
  >
    {#if isExpanded}{@render viewerCard(true)}{/if}
  </dialog>
</div>
