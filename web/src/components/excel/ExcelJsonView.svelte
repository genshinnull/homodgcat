<script lang="ts">
  import Crosshair from "@lucide/svelte/icons/crosshair";
  import Maximize2 from "@lucide/svelte/icons/maximize-2";
  import MessageSquareText from "@lucide/svelte/icons/message-square-text";
  import Minimize2 from "@lucide/svelte/icons/minimize-2";
  import { onDestroy, tick, untrack } from "svelte";
  import type { Attachment } from "svelte/attachments";

  import { jumpBar } from "@/components/excel/ExcelPageLayout.svelte";
  import { localeLang } from "@/components/search/BilingualText.svelte";
  import * as UI from "@/components/shared";
  import { DebouncedAbort } from "@/components/shared/combobox.svelte.ts";
  import * as Ic from "@/components/shared/icons.ts";
  import type * as T from "@/generated/types";
  import * as cache from "@/lib/excel-client-cache.ts";
  import * as era from "@/lib/excel-era.ts";
  import { valueColorClass } from "@/lib/excel-format.ts";
  import * as idx from "@/lib/excel-json-index.ts";
  import * as ej from "@/lib/excel-json.ts";
  import * as exUrl from "@/lib/excel-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import { replaceInertiaUrlState } from "@/lib/inertia-history.ts";
  import type { Locale } from "@/lib/search-url.ts";
  import { AsyncResource } from "@/lib/ui.svelte.ts";
  import { cn } from "@/lib/utils.ts";
  import { RowMeasureBatch, VirtualHeightModel } from "@/lib/virtual-list.ts";

  type ScrollAlign = "start" | "center" | "nearest";
  type MobPanel = "none" | "find" | "jump";
  type ResolvedAnn = { key: string; text: string | null; secondaryText: string | null };
  type FmtLine = ReturnType<typeof ej.parseCanonicalJsonLine>;
  type MatchSpans = readonly ej.LineMatchSpan[];
  type Ann = cache.ExcelLocaleAnnotations;
  type AnnRes = AsyncResource<Ann>;
  type SearchRes = idx.ExcelJsonSearchResult;
  type Obj = Record<string, unknown>;
  type Tok = readonly [string, number, string, boolean?];
  type LandOpt = Partial<Record<"exit" | "now" | "url" | "pick", boolean>> & {
    rec?: string | null;
  };
  const EMPTY_PROJ: idx.ExcelDisplayProjection = { mode: "all", rowCount: 0, rows: null };
  const BTN = { type: "button" } as const;
  const MU = "text-muted-foreground";
  const HASH_BTN =
    "ui-hit-expand inline-flex items-center rounded-sm bg-accent/70 px-0.5 font-mono font-medium text-accent-foreground underline decoration-primary/40 underline-offset-2 transition-colors hover:bg-accent hover:text-primary";
  const HASH_B = { ...BTN, class: HASH_BTN } as const;
  const INLINE_ANN =
    "ui-panel-subtle ml-1.5 inline-flex items-baseline gap-x-1.5 rounded-md px-1.5 py-0.5 align-baseline font-sans text-xs leading-snug whitespace-nowrap sm:ml-2.5 sm:px-2";
  const GAP_ROW =
    "ui-meta-xs flex items-center gap-2 border-y border-border-subtle bg-surface-subtle/80 px-3 py-1.5 select-none";
  const ROW_NUM =
    "json-ln ui-hit-expand shrink-0 text-right text-xs tabular-nums select-none focus-visible:rounded-sm sm:text-[0.6875rem]";
  const RN_ACT = `${ROW_NUM} font-medium text-primary hover:underline`;
  const RN_DEF = `${ROW_NUM} text-muted-foreground/65 hover:text-primary`;
  const ROW_C = "flex flex-col border-l-2 transition-colors";
  const ROW_HL = `${ROW_C} border-l-primary bg-excel-highlight`;
  const ROW_DEF = `${ROW_C} border-l-transparent hover:bg-surface-subtle/60`;
  const ROW_LN =
    "flex items-baseline gap-1 px-1 font-mono text-xs leading-snug sm:gap-2.5 sm:px-2.5";
  const ANN_BOX =
    "json-ann-box sticky left-2 mr-2 mb-1 self-start rounded-r-md border-l-2 border-primary/40 bg-surface-subtle/75 px-2.5 py-1.5 font-mono text-xs sm:mr-3 sm:rounded-md sm:border sm:border-border-subtle sm:bg-surface-subtle";
  const ANN_BTXT = "font-sans text-xs leading-snug break-words whitespace-pre-wrap text-foreground";
  const S_COL = "flex min-w-0 flex-col gap-0.5";
  const S_SEC = `${S_COL} ui-bilingual-split pt-1.5 md:pl-3`;
  const B_GRID = "grid gap-1.5 md:grid-cols-2 md:gap-3";
  const LOC_B = "ui-meta-xs font-medium";
  const LOC_I = `${LOC_B} text-muted-foreground/80`;
  const STAT_C = "ui-meta-xs shrink-0 px-0.5 sm:px-1";
  const STAT_ZERO = `${STAT_C} text-diff-del-foreground`;
  const ERR_C = "font-mono text-diff-del-foreground";
  const MK_ACT = "rounded-[2px] px-0 bg-primary text-primary-foreground ring-1 ring-primary";
  const MK_DEF = "rounded-[2px] px-0 bg-mark text-mark-foreground";
  const FIND_WRAP =
    "flex min-w-0 flex-1 flex-col gap-1.5 sm:h-8 sm:basis-56 sm:flex-row sm:items-center sm:gap-1 sm:rounded-lg sm:border sm:bg-surface-subtle sm:px-2 sm:transition-colors sm:focus-within:border-ring sm:focus-within:ring-2 sm:focus-within:ring-ring/30";
  const FIND_ROW1 =
    "flex h-9 min-w-0 flex-1 items-center gap-1.5 rounded-lg border bg-surface-subtle px-2.5 transition-colors focus-within:border-ring focus-within:ring-2 focus-within:ring-ring/30 sm:contents";
  const FIND_IN =
    "h-full min-w-0 flex-1 bg-transparent font-mono text-base text-foreground placeholder:font-sans placeholder:text-[0.8125rem] placeholder:text-muted-foreground focus:outline-none md:text-xs md:placeholder:text-xs";
  const FIND_A = { type: "text", spellcheck: false, autocomplete: "off", class: FIND_IN } as const;
  const ERR_ID = "excel-json-regex-error";
  const FIND_ERR = { "aria-invalid": "true", "aria-describedby": ERR_ID } as const;
  const OPT_C = "ui-btn min-w-6 rounded-sm px-1 font-mono font-semibold sm:px-1.5";
  const OPT_A = { ...BTN, "data-size": "xs", class: OPT_C } as const;
  const ANN_ON = { ...BTN, class: "ui-btn hidden sm:inline-flex" } as const;
  const ANN_OFF = { ...BTN, class: "ui-btn hidden border-border sm:inline-flex" } as const;
  const EXP_B = {
    ...BTN,
    "data-variant": "subtle",
    class: "ui-btn hidden border-border sm:inline-flex",
  } as const;
  const SEG_S = { size: "sm", class: "h-auto", buttonClass: "h-6 tabular-nums" } as const;
  const SEG_MOB = {
    size: "xs",
    class: "h-auto",
    buttonClass: "px-1 tabular-nums",
  } as const;
  const JUMP_B = "ui-badge border-primary/35 bg-accent font-mono text-accent-foreground";
  const REC_LNK = "ui-link inline-flex items-center gap-1 font-medium text-primary";
  const CARD_E = "debut-scope flex h-full w-full flex-col overflow-hidden bg-card";
  const CARD_I =
    "debut-scope flex h-[clamp(26rem,calc(100dvh-15rem),54rem)] flex-col overflow-hidden rounded-xl border border-border bg-card";
  const VP_C = "relative min-h-0 flex-1 overflow-auto overscroll-contain py-1";
  const SPACER_C = "relative h-[var(--spacer-h)] min-w-full overflow-y-clip";
  const LIST_C = "absolute top-0 left-0 w-max min-w-full translate-y-[var(--list-y)]";
  const DLG_CLS =
    "fixed inset-0 m-0 h-dvh max-h-none w-full max-w-none overflow-hidden bg-card p-0 text-foreground shadow-2xl outline-none sm:m-auto sm:h-[calc(100dvh-2rem)] sm:w-[calc(100vw-2rem)] sm:rounded-xl sm:border sm:border-border";
  const lineToks = (pr: FmtLine, hasAnn: boolean): Tok[] => {
    const i0 = pr.indent.length;
    const c0 = i0 + (pr.keyToken?.length ?? 0) + pr.colon.length;
    const out: Tok[] = [[pr.indent, 0, ""]];
    if (pr.keyToken !== null)
      out.push([pr.keyToken, i0, "text-code-key"], [pr.colon, i0 + pr.keyToken.length, MU]);
    out.push(
      [pr.valueToken, c0, hasAnn ? "" : valueColorClass(pr.valueKind), hasAnn],
      [pr.trailingComma, c0 + pr.valueToken.length, MU],
    );
    return out;
  };
  const countLines = (t: string | null, cols: number) =>
    t ? t.split("\n").reduce((s, seg) => s + Math.max(1, Math.ceil(seg.length / cols)), 0) : 1;
  const raf = (fn: () => void) => {
    if (typeof window === "undefined") return undefined;
    const id = requestAnimationFrame(fn);
    return () => cancelAnimationFrame(id);
  };
  let p: {
    filename: string;
    shortSha: string;
    state: T.ExcelFileQueryState;
    meta: T.ExcelFileMeta;
    versions: readonly T.VersionOption[];
    error: string | null;
    historyOpen?: boolean;
    onOpenHistory: (textKey: string) => void;
    onHighlightLineChange?: (line: number | null) => void;
    onSearchStateChange?: (q: string, cs: boolean, regex: boolean) => void;
    onExpandedChange?: (expanded: boolean) => void;
  } = $props();
  const { fmt, num, count } = i18n;
  const [cm, f, ctrl] = $derived([i18n.t.common, i18n.t.excel.file, i18n.t.controls]);
  const eraT = $derived(f.era);
  const { filename, shortSha, meta, state: qs } = $derived(p);
  const { channel, locale, secondary_locale: secondaryLocale } = $derived(qs);
  const reqBase = $derived({ shortSha, channel, filename });
  const secLocale = $derived(meta.secondary_locale ?? secondaryLocale ?? null);
  const [priLang, secLang] = $derived([localeLang(meta.locale), localeLang(secLocale)]);
  const [hasSec, hasHashes] = $derived([secLocale !== null, (meta.hash_count ?? 0) > 0]);
  const cKey = $derived(`${shortSha}:${channel}:${filename}`);
  const [pKey, sKey] = $derived([`${cKey}:${locale}`, secLocale ? `${cKey}:${secLocale}` : ""]);
  const cRes = new AsyncResource<cache.ExcelContentCacheEntry>();
  const [pRes, sRes] = [new AsyncResource<Ann>(), new AsyncResource<Ann>()];
  const [searchTimer, urlTimer] = [new DebouncedAbort(), new DebouncedAbort()];
  const measureBatch = new RowMeasureBatch();
  let showAnn = $state(true);
  const st = $derived.by(() => {
    void cKey;
    const { q, cs, regex, line: hl, record: recId } = qs;
    const [expanded, find, mode, matchIdx] = [false, q, "all" as idx.ExcelJsonFilterMode, -1];
    const mobPanel = (q ? "find" : "none") as MobPanel;
    const jump = recId !== null ? `#${recId}` : hl !== null ? `L${hl}` : "";
    const err = null as string | null;
    const s = $state({
      expanded,
      find,
      q,
      cs,
      regex,
      mode,
      matchIdx,
      hl,
      recId,
      jump,
      err,
      mobPanel,
      eraMode: false,
      eraFilter: null as era.EraFilter | null,
      eraAnchor: null as number | null,
    });
    return s;
  });
  const vp = $state({
    top: 0,
    h: 520,
    w: typeof window !== "undefined" ? Math.min(960, window.innerWidth) : 960,
    rev: 0,
    seq: 0,
  });
  const rt = {
    vpEl: null as HTMLDivElement | null,
    findEl: null as HTMLInputElement | null,
    expandBtn: null as HTMLButtonElement | null,
    pending: null as { idx: number; align: ScrollAlign } | null,
    savedAnchor: null as number | null,
    prevModel: null as VirtualHeightModel | null,
    prevProj: null as idx.ExcelDisplayProjection | null,
    initSig: null as string | null,
    recRetry: false,
    compEnd: null as number | null,
    rafId: null as number | null,
    rowObs: null as ResizeObserver | null,
  };
  const bindFind: Attachment<HTMLInputElement> = (el) => (
    (rt.findEl = el),
    () => void (rt.findEl === el && (rt.findEl = null))
  );
  const cachedC = () => cache.getCachedExcelContent(shortSha, channel, filename);
  const cachedAnn = (l: Locale) => cache.getCachedExcelAnnotations(shortSha, channel, filename, l);
  const activeContent = $derived(cRes.isLoaded(cKey) ? cRes.data : cachedC());
  const getAnn = (r: AnnRes, loc: Locale | null, k: string) =>
    !hasHashes || !loc ? null : r.isLoaded(k) ? r.data : cachedAnn(loc);
  const [priAnn, secAnn] = $derived([getAnn(pRes, locale, pKey), getAnn(sRes, secLocale, sKey)]);
  const isContentErr = $derived(!activeContent && cRes.isError(cKey));
  const priAnnErr = $derived(hasHashes && pRes.isError(pKey));
  const secAnnErr = $derived(hasHashes && secLocale !== null && sRes.isError(sKey));
  const isSecAnnLoading = $derived(showAnn && hasHashes && !!secLocale && !secAnn && !secAnnErr);
  const isAnnLoading = $derived(
    ((showAnn || st.eraMode) && hasHashes && !priAnn && !priAnnErr) || isSecAnnLoading,
  );
  const hasEraData = $derived(
    hasHashes && priAnn !== null && Object.keys(priAnn.valueFirstSeenSeqs).length > 0,
  );
  const eraIndex = $derived.by(() =>
    st.eraMode && hasEraData && activeContent && priAnn
      ? era.computeExcelEraIndex(activeContent.index, priAnn, p.versions, channel)
      : null,
  );
  const activeEraFilter = $derived(eraIndex ? st.eraFilter : null);
  const searchRes = $derived(
    activeContent && st.q
      ? idx.searchExcelJson(activeContent.index, st.q, { caseSensitive: st.cs, regex: st.regex })
      : null,
  );
  const searchErr = $derived(searchRes?.error ?? null);
  const queryActive = $derived(st.q.length > 0 && searchErr === null);
  const hasMatches = $derived(queryActive && (searchRes?.totalMatches ?? 0) > 0);
  const effMode = $derived<idx.ExcelJsonFilterMode>(queryActive ? st.mode : "all");
  const proj = $derived(
    activeContent
      ? era.buildEraDisplayProjection(
          activeContent.index,
          searchRes,
          effMode,
          eraIndex,
          activeEraFilter,
        )
      : EMPTY_PROJ,
  );
  const narrowVp = $derived(vp.w < 640);
  const lnDigits = $derived(
    Math.max(2, String(activeContent?.index.lineCount ?? meta.total_lines ?? 1).length),
  );
  const gutterCols = $derived(lnDigits + (eraIndex ? 7 : 0));
  const versionLabels = $derived(new Map(p.versions.map((v) => [v.seq_idx, v.label])));
  const annAt = (ln: number): ResolvedAnn | null => {
    const pri = hasHashes && priAnn ? cache.lookupAnnotationAtLine(priAnn, ln) : null;
    if (!pri) return null;
    const sec = hasSec && secAnn ? cache.lookupAnnotationAtLine(secAnn, ln)?.text : null;
    return { key: pri.key, text: pri.text, secondaryText: sec ?? null };
  };
  const heightModel = $derived.by(() => {
    const model = new VirtualHeightModel(proj.rowCount, narrowVp ? 26 : 20);
    if (!proj.rowCount) return model;
    const estVpW = Math.max(240, Math.floor(vp.w));
    const [pCols, sCols] = narrowVp ? [34, 34] : [56, 44];
    const est = (r: number, ln: number) => {
      const ann = annAt(ln);
      if (!ann) return;
      const lineChars = activeContent ? idx.getExcelLine(activeContent.index, ln - 1).length : 24;
      if (
        ej.shouldInlineAnnotation(
          ann.text,
          ann.secondaryText,
          hasSec,
          estVpW,
          lineChars,
          gutterCols,
        )
      )
        return model.setEstimatedHeight(r, 24);
      const ls = Math.max(
        countLines(ann.text, pCols),
        hasSec ? countLines(ann.secondaryText, sCols) : 0,
      );
      model.setEstimatedHeight(r, (hasSec ? 62 : 42) + Math.min(28, ls) * 17);
    };
    if (proj.rows) {
      for (let r = 0; r < proj.rowCount; r += 1) {
        const v = proj.rows[r] ?? -1;
        if (v < 0) model.setEstimatedHeight(r, 28);
        else if (showAnn && priAnn) est(r, v + 1);
      }
    } else if (showAnn && priAnn)
      for (const ln of priAnn.lines) if (ln >= 1 && ln <= proj.rowCount) est(ln - 1, ln);
    return model;
  });
  const vpRange = $derived.by(
    () => (void vp.rev, heightModel.computeViewportRange(vp.top, vp.h, 18)),
  );
  const visibleRows = $derived.by(() => {
    const { startIndex: s0, endIndex: e0 } = vpRange;
    return Array.from({ length: Math.max(0, e0 - s0 + 1) }, (_, i) => s0 + i);
  });
  const combinedErr = $derived(st.err ?? p.error);
  const mo = (value: idx.ExcelJsonFilterMode, label: string) => ({ value, label });
  const modeOpts = $derived(
    !searchRes
      ? []
      : [
          mo("all", i18n.t.dialogue.families.all),
          mo("records", count(f.jsonModeRecords, searchRes.matchedRecordCount)),
          mo("lines", count(f.jsonModeLines, searchRes.uniqueMatchedLines.length)),
        ],
  );
  const shortModeOpts = $derived(
    !searchRes
      ? []
      : [
          mo("all", f.jsonModeAll),
          mo("records", f.jsonModeRecordsShort),
          mo("lines", f.jsonModeLinesShort),
        ],
  );
  onDestroy(() => {
    for (const x of [searchTimer, urlTimer]) x.cancel();
    for (const r of [cRes, pRes, sRes]) r.dispose();
    if (rt.rafId !== null && typeof window !== "undefined") cancelAnimationFrame(rt.rafId);
    rt.rowObs?.disconnect();
    rt.rowObs = null;
    measureBatch.clear();
  });
  const vpH = (n: HTMLDivElement) => Math.max(1, n.clientHeight || vp.h);
  const clearMeas = () => (heightModel.clearMeasurements(), measureBatch.clear());
  const applyScroll = (n: HTMLDivElement, m: VirtualHeightModel, r: number, align: ScrollAlign) =>
    (n.scrollTop = vp.top = m.computeScrollTopForRow(r, vpH(n), align, n.scrollTop));
  const queueScroll = (idx: number, align: ScrollAlign = "center") => (
    (rt.pending = { idx, align }),
    (vp.seq += 1)
  );
  const matchAt = (r: SearchRes, n: number) =>
    Math.max(
      0,
      r.matchLines.findIndex((l) => l >= n),
    );
  const baseU = $derived({ channel, locale, secondaryLocale });
  const fileUrl = (ex: Parameters<typeof exUrl.buildExcelFileUrl>[1]) =>
    exUrl.buildExcelFileUrl(filename, { ...baseU, ...ex });
  function syncUrlNow(): void {
    urlTimer.cancel();
    if (typeof window === "undefined") return;
    const { q, cs, regex, recId: record, hl } = st;
    const patch = { q, cs, regex, line: record === null ? hl : null, record };
    replaceInertiaUrlState(fileUrl({ view: "json", ...patch }), { ...qs, ...patch });
  }
  function land(lineNo: number, o: LandOpt = {}): void {
    if (!activeContent?.index.lineCount) return;
    const clamped = Math.max(1, Math.min(activeContent.index.lineCount, lineNo));
    const line0 = clamped - 1;
    st.err = null;
    if (o.rec !== undefined) st.recId = o.rec;
    p.onHighlightLineChange?.((st.hl = clamped));
    if (o.pick && hasMatches && searchRes) st.matchIdx = matchAt(searchRes, line0);
    const rowIdx = o.exit && st.mode !== "all" ? -1 : idx.findDisplayRowForLine(proj, line0);
    if (rowIdx !== -1 && rowIdx < heightModel.count) {
      if (o.now !== false && rt.vpEl) {
        applyScroll(rt.vpEl, heightModel, rowIdx, "center");
        rt.pending = null;
      } else queueScroll(rowIdx);
    } else if (st.mode !== "all" || st.eraFilter !== null) {
      st.mode = "all";
      st.eraFilter = null;
      st.eraAnchor = null;
      queueScroll(line0);
    }
    if (o.url) syncUrlNow();
  }
  const focusMatch = (i: number, now: boolean) => (
    (st.matchIdx = i),
    land((searchRes!.matchLines[i] ?? 0) + 1, { rec: null, now })
  );
  function resolveRec(id: string, ann: Ann | null, wait = false, url = false) {
    const line = idx.resolveRecordStartLine(activeContent!.index, id, ann?.lines ?? null);
    if (line !== null) land(line, url ? { rec: id, url: true } : { pick: true });
    else if (wait) rt.recRetry = true;
    else st.err = fmt(f.jsonRecordNotFound, { record: id, filename });
  }
  function commitQuery(nextQ: string, autoJump: boolean, immediateUrl = false): void {
    searchTimer.cancel();
    let startLine = st.hl !== null ? st.hl - 1 : proj.rows ? 0 : vpRange.visibleStart;
    if (st.hl === null && proj.rows) {
      for (let r = vpRange.visibleStart; r < proj.rowCount; r += 1)
        if ((proj.rows[r] ?? -1) >= 0) {
          startLine = proj.rows[r]!;
          break;
        }
    }
    st.q = nextQ;
    p.onSearchStateChange?.(st.q, st.cs, st.regex);
    if (!nextQ || !hasMatches || !searchRes) {
      st.matchIdx = -1;
      if (!nextQ) {
        st.mode = "all";
        if (!rt.vpEl) vp.top = 0;
      }
    } else if (autoJump) focusMatch(matchAt(searchRes, startLine), false);
    else st.matchIdx = 0;
    if (immediateUrl) syncUrlNow();
    else if (typeof window !== "undefined") urlTimer.schedule(syncUrlNow, 180);
  }
  const flushSearch = () => (
    searchTimer.cancel(),
    st.q === st.find ? false : (commitQuery(st.find, false), true)
  );
  const clearFind = () => commitQuery((st.find = ""), false, true);
  function onFindInput(e: Event & { currentTarget: HTMLInputElement }): void {
    const q = (st.find = e.currentTarget.value);
    p.onSearchStateChange?.(q, st.cs, st.regex);
    searchTimer.schedule(() => commitQuery(q, true), 110);
  }
  function stepMatch(delta: 1 | -1): void {
    const changed = flushSearch();
    if (!hasMatches || !searchRes) return;
    const n = searchRes.totalMatches;
    focusMatch(st.matchIdx < 0 ? (delta > 0 ? 0 : n - 1) : (st.matchIdx + delta + n) % n, !changed);
    syncUrlNow();
  }
  function setFilterMode(next: idx.ExcelJsonFilterMode): void {
    if (st.mode === next) return;
    st.mode = next;
    const ln0 =
      hasMatches && searchRes && st.matchIdx >= 0 ? (searchRes.matchLines[st.matchIdx] ?? -1) : -1;
    if (activeContent && ln0 >= 0)
      return void queueScroll(Math.max(0, idx.findDisplayRowForLine(proj, ln0)), "center");
    vp.top = 0;
    if (rt.vpEl) rt.vpEl.scrollTop = 0;
  }
  function onFindKeydown(e: KeyboardEvent): void {
    if (e.key === "Enter") {
      e.preventDefault();
      if (e.isComposing || (rt.compEnd !== null && Math.abs(e.timeStamp - rt.compEnd) < 50)) return;
      if (flushSearch()) {
        if (hasMatches && searchRes) focusMatch(e.shiftKey ? searchRes.totalMatches - 1 : 0, false);
        syncUrlNow();
      } else stepMatch(e.shiftKey ? -1 : 1);
    } else if (e.key === "Escape") {
      if (st.find) {
        e.preventDefault();
        e.stopPropagation();
        clearFind();
      } else if (!st.expanded) rt.findEl?.blur();
    }
  }
  const onWinKey = (e: KeyboardEvent) => {
    if (p.historyOpen || !(e.metaKey || e.ctrlKey) || e.altKey || !/^f$/i.test(e.key)) return;
    e.preventDefault();
    if (st.mobPanel !== "find") st.mobPanel = "find";
    void tick().then(() => (rt.findEl?.focus(), rt.findEl?.select()));
  };
  function submitJump(e: SubmitEvent): void {
    e.preventDefault();
    const t = activeContent ? exUrl.parseJumpInput(st.jump, { defaultBare: "line" }) : null;
    if (!t || !activeContent) return;
    if (t.kind === "line") land(t.line, { rec: null, url: true });
    else resolveRec(t.recordId, priAnn, false, true);
  }
  function setExpanded(next: boolean, trigger?: HTMLButtonElement | null): void {
    if (st.expanded === next) return;
    if (next && trigger) rt.expandBtn = trigger;
    rt.savedAnchor = vpRange.visibleStart;
    clearMeas();
    st.expanded = next;
    p.onExpandedChange?.(next);
    if (!next) raf(() => rt.expandBtn?.focus());
  }
  const toggleMobPanel = (panel: "find" | "jump", jumpId: string) => {
    const next: MobPanel = st.mobPanel === panel ? "none" : panel;
    st.mobPanel = next;
    if (next === "find") void tick().then(() => rt.findEl?.focus());
    else if (next === "jump" && typeof document !== "undefined")
      void tick().then(() => document.getElementById(jumpId)?.focus());
  };
  const flushMeasure = () => {
    rt.rafId = null;
    const range = vpRange;
    const { changed, anchorDelta } = measureBatch.flush(heightModel, range.visibleStart);
    if (!changed) return;
    if ((anchorDelta || heightModel.isScaled) && rt.vpEl && rt.vpEl.scrollTop > 0) {
      const log = Math.max(0, range.logicalScrollTop + anchorDelta);
      const y = heightModel.logicalToPhysicalScroll(log, vpH(rt.vpEl));
      if (Math.abs(y - rt.vpEl.scrollTop) >= 0.5) rt.vpEl.scrollTop = vp.top = y;
    }
    vp.rev += 1;
  };
  const observeRow: Attachment<HTMLElement> = (node) => {
    if (typeof ResizeObserver === "undefined") return;
    rt.rowObs ??= new ResizeObserver((entries) => {
      let queued = false;
      for (const e of entries) {
        const i = Number.parseInt((e.target as HTMLElement).dataset.rowIndex ?? "", 10);
        const h = e.borderBoxSize?.[0]?.blockSize ?? e.contentRect.height;
        if (Number.isFinite(i) && h > 0) {
          measureBatch.record(heightModel, i, h);
          queued = true;
        }
      }
      if (queued && rt.rafId === null && typeof window !== "undefined")
        rt.rafId = requestAnimationFrame(flushMeasure);
    });
    rt.rowObs.observe(node);
    return () => rt.rowObs?.unobserve(node);
  };
  const attC = cRes.attach(() =>
    cachedC() ? null : { key: cKey, fetch: (sig) => cache.fetchExcelContent(reqBase, sig) },
  );
  const annAtt = (r: AnnRes, getLoc: () => Locale | null, need: () => boolean) =>
    r.attach(() => {
      const l = hasHashes && need() ? getLoc() : null;
      if (!l || cachedAnn(l)) return null;
      const fetch = (s: AbortSignal) => cache.fetchExcelAnnotations({ ...reqBase, locale: l }, s);
      return { key: `${cKey}:${l}`, fetch };
    });
  const [attP, attS] = [
    annAtt(
      pRes,
      () => locale,
      () => showAnn || st.eraMode,
    ),
    annAtt(
      sRes,
      () => secLocale,
      () => showAnn,
    ),
  ];
  const syncInit: Attachment<HTMLElement> = () => {
    const [content, ann, failed] = [activeContent, priAnn, priAnnErr];
    if (!content) return;
    if (rt.recRetry && qs.record !== null && (ann !== null || failed)) {
      rt.recRetry = false;
      return untrack(() => resolveRec(qs.record!, ann));
    }
    const sig = `${content.key}|${qs.line ?? ""}|${qs.record ?? ""}|${qs.q}|${+qs.cs}|${+qs.regex}`;
    if (rt.initSig === sig) return;
    rt.initSig = sig;
    untrack(() => {
      if (qs.record !== null) resolveRec(qs.record, ann, hasHashes && !ann && !failed);
      else if (qs.line !== null) land(qs.line, { pick: true });
      else if (hasMatches && searchRes) focusMatch(0, true);
    });
  };
  const setVpDim = (w: number, h: number) => {
    if (h > 0) vp.h = h;
    if (w > 0) vp.w = w;
  };
  const onVpResize = (entries: ResizeObserverEntry[]) => {
    const r = entries[0]?.contentRect;
    if (!r) return;
    const prevW = vp.w;
    setVpDim(r.width, r.height);
    if (r.width > 0 && Math.abs(r.width - prevW) >= 24) {
      clearMeas();
      vp.rev += 1;
    }
  };
  const attachViewport: Attachment<HTMLDivElement> = (node) => {
    rt.vpEl = node;
    setVpDim(node.clientWidth, node.clientHeight);
    if (!rt.pending && rt.savedAnchor === null) vp.top = node.scrollTop;
    const obs = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(onVpResize);
    obs?.observe(node);
    return () => (
      obs?.disconnect(),
      rt.vpEl === node && (rt.vpEl = rt.prevModel = rt.prevProj = null)
    );
  };
  const syncPendingScroll: Attachment<HTMLDivElement> = (node) => {
    const [model, curProj, oldM] = [heightModel, proj, rt.prevModel];
    void vp.seq;
    const same = rt.prevProj === curProj && oldM !== null && oldM !== model;
    [rt.prevModel, rt.prevProj] = [model, curProj];
    const pnd = rt.pending;
    if (pnd || rt.savedAnchor !== null) {
      const [rIdx, align] = [pnd ? pnd.idx : rt.savedAnchor!, pnd?.align ?? "start"] as const;
      return raf(() => {
        if (rt.vpEl !== node) return;
        applyScroll(node, model, rIdx, align);
        if (pnd) rt.pending = null;
        else rt.savedAnchor = null;
      });
    }
    if (!same || node.scrollTop <= 0) return;
    const oldR = oldM.computeViewportRange(node.scrollTop, vpH(node), 0);
    const hl = untrack(() => st.hl);
    const hlRow = hl !== null ? idx.findDisplayRowForLine(curProj, hl - 1) : -1;
    const useHl = hlRow >= oldR.visibleStart && hlRow <= oldR.visibleEnd;
    const [row, al] = [useHl ? hlRow : oldR.visibleStart, useHl ? "center" : "start"] as const;
    return raf(() => rt.vpEl === node && !rt.pending && applyScroll(node, model, row, al));
  };
  const syncExpandDialog: Attachment<HTMLDialogElement> = (d) => {
    if (st.expanded && !d.open) {
      d.showModal();
      d.focus({ preventScroll: true });
    } else if (!st.expanded && d.open) d.close();
  };
  const retryAll = () =>
    [isContentErr && cRes, priAnnErr && pRes, secAnnErr && sRes].forEach((r) => r && r.retry());
  const setJump = (v: string) => (st.jump = v);
  const togOpt = (o: "cs" | "regex") => ((st[o] = !st[o]), commitQuery(st.find, !!st.find, true));
  const annSides = (a: ResolvedAnn) => {
    const pri = [meta.locale, priLang, a.text, false, false] as const;
    return hasSec && secLocale
      ? [pri, [secLocale, secLang, a.secondaryText, isSecAnnLoading, true] as const]
      : [pri];
  };
  const sideCls = (bm: boolean, m: boolean, s: boolean) =>
    bm ? (s ? S_SEC : S_COL) : m ? "inline-flex items-baseline gap-1" : "contents";
  const txtCls = (block: boolean, isSec: boolean) =>
    block ? ANN_BTXT : isSec ? MU : "text-foreground";
  const missCls = (b: boolean, l: boolean) =>
    cn(
      "font-sans text-muted-foreground italic",
      b && "text-xs",
      l && "inline-flex items-center gap-1",
    );
  const missTxt = (loc: Locale, l: boolean) =>
    fmt(l ? f.jsonLoadingLocale : f.unresolvedHash, { locale: loc });
  const hashBtnA = (a: ResolvedAnn) => {
    const onclick = () => p.onOpenHistory(a.key);
    const debutVer = era.lookupHashDebutLabel(priAnn, versionLabels, a.key);
    const title = debutVer
      ? fmt(f.jsonOpenHashHistoryWithDebut, { hash: a.key, version: debutVer })
      : fmt(f.jsonOpenHashHistory, { hash: a.key });
    return { ...HASH_B, onclick, title };
  };
  const rowInfo = (rawEntry: number) => {
    const [lineNo, rawLine] = [rawEntry + 1, idx.getExcelLine(activeContent!.index, rawEntry)];
    const pr = ej.parseCanonicalJsonLine(rawLine);
    const spans = queryActive
      ? idx.getLineMatchSpans(rawLine, rawEntry, searchRes, st.matchIdx)
      : [];
    const [ann, isLines] = [annAt(lineNo), effMode === "lines"];
    const inlineAnn =
      showAnn &&
      ann !== null &&
      ej.shouldInlineAnnotation(
        ann.text,
        ann.secondaryText,
        hasSec,
        vp.w,
        rawLine.length,
        gutterCols,
      );
    const recDebut = eraIndex
      ? era.resolveRecordLineDebut(activeContent!.index, eraIndex, rawEntry)
      : null;
    const onclick = () => land(lineNo, { rec: null, exit: isLines, url: true });
    const [title, cls] = [isLines ? f.jsonRevealInContext : undefined, isLines ? RN_ACT : RN_DEF];
    const lnBtn = { ...BTN, onclick, title, class: cls };
    return { lineNo, pr, spans, ann, inlineAnn, recDebut, lnBtn };
  };
  const [oninput, onkeydown] = [onFindInput, onFindKeydown];
  const oncompositionend = (ev: CompositionEvent) => (rt.compEnd = ev.timeStamp);
  const FIND_IN_A = { ...FIND_A, oninput, onkeydown, oncompositionend };
  const errA = $derived(searchErr !== null ? FIND_ERR : {});
  const findDyn = $derived({ value: st.find, placeholder: f.jsonFindPlaceholder, ...errA });
  const statC = $derived(searchRes?.totalMatches ? STAT_C : STAT_ZERO);
  const togBtn = (base: Obj, on: boolean, offV: string, onclick: () => void, lbl?: string) => {
    const [v, a] = [on ? "primary" : offV, lbl ? { "aria-label": lbl, title: lbl } : {}];
    return { ...base, "aria-pressed": on, "data-variant": v, ...a, onclick };
  };
  const togAnn = () => (showAnn = !showAnn);
  const annBtnA = $derived(togBtn(showAnn ? ANN_ON : ANN_OFF, showAnn, "subtle", togAnn));
  const togEra = () => {
    st.eraMode = !st.eraMode;
    if (!st.eraMode) {
      st.eraFilter = null;
      st.eraAnchor = null;
    }
  };
  const eraBtnA = $derived(togBtn(st.eraMode ? ANN_ON : ANN_OFF, st.eraMode, "subtle", togEra));
  const clearEraFilter = () => {
    st.eraFilter = null;
    st.eraAnchor = null;
    vp.top = 0;
    if (rt.vpEl) rt.vpEl.scrollTop = 0;
  };
  const applyEraFilter = (next: {
    readonly filter: era.EraFilter | null;
    readonly anchorSeq: number | null;
  }) => {
    st.eraFilter = next.filter;
    st.eraAnchor = next.anchorSeq;
    vp.top = 0;
    if (rt.vpEl) rt.vpEl.scrollTop = 0;
  };
  const onBarClick = (seqIdx: number, e: MouseEvent) =>
    applyEraFilter(era.selectPatchBar(st.eraFilter, st.eraAnchor, seqIdx, e.shiftKey));
  const onMajorClick = (g: era.MajorEraGroup) =>
    applyEraFilter(era.toggleMajorEraFilter(st.eraFilter, g));
  const onUnlocClick = () => applyEraFilter(era.toggleUnlocalizedEraFilter(st.eraFilter));
  const isBarSel = (seqIdx: number, flt: era.EraFilter | null) =>
    flt !== null && flt.kind === "range" && seqIdx >= flt.minSeq && seqIdx <= flt.maxSeq;
  const isMajorSel = (g: era.MajorEraGroup, flt: era.EraFilter | null) =>
    flt !== null &&
    flt.kind === "range" &&
    flt.major === g.major &&
    flt.minSeq === g.minSeq &&
    flt.maxSeq === g.maxSeq;
  const eraFilterCount = $derived(
    eraIndex && activeEraFilter ? era.countEraFilterMatches(eraIndex, activeEraFilter) : 0,
  );
  const eraFilterLabel = $derived.by(() => {
    if (!eraIndex || !activeEraFilter) return "";
    const c = num(eraFilterCount);
    if (activeEraFilter.kind === "unlocalized") return fmt(eraT.filterUnlocalized, { count: c });
    if (activeEraFilter.major !== undefined)
      return fmt(eraT.filterMajor, { major: `${activeEraFilter.major}.x`, count: c });
    const from = eraIndex.seqToVersion.get(activeEraFilter.minSeq)?.label ?? "";
    const to = eraIndex.seqToVersion.get(activeEraFilter.maxSeq)?.label ?? "";
    if (activeEraFilter.minSeq === activeEraFilter.maxSeq || !to || from === to)
      return fmt(eraT.filterSingle, { version: from || to, count: c });
    return fmt(eraT.filterRange, { from, to, count: c });
  });
  const expBtnA = (exp: boolean, title: string) => ({
    ...EXP_B,
    "aria-label": title,
    title,
    onclick: (e: MouseEvent & { currentTarget: HTMLButtonElement }) =>
      setExpanded(!exp, exp ? null : e.currentTarget),
  });
  const segA = $derived({ options: modeOpts, value: effMode, onSelect: setFilterMode });
  const segMobA = $derived({ options: shortModeOpts, value: effMode, onSelect: setFilterMode });
  const onVpScroll = (e: UIEvent & { currentTarget: HTMLDivElement }) =>
    (vp.top = e.currentTarget.scrollTop);
  const vpW = $derived(`${Math.max(240, Math.floor(vp.w))}px`);
  const dlgLbl = $derived(`${filename} — ${f.tabJson}`);
  const lineCnt = $derived(count(f.metaLines, activeContent?.index.lineCount ?? meta.total_lines));
  const jumpLbl = $derived(st.hl !== null ? fmt(f.jumpedToLine, { line: num(st.hl) }) : "");
  const closeExp = () => setExpanded(false);
  const matchStat = $derived.by(() => {
    if (!searchRes) return "";
    if (!searchRes.totalMatches) return cm.noMatches;
    const cur = num(st.matchIdx >= 0 ? st.matchIdx + 1 : 0);
    return `${cur} / ${num(searchRes.totalMatches)}${searchRes.matchesCapped ? "+" : ""}`;
  });
</script>

<svelte:window onkeydown={onWinKey} />
{#snippet tok([text, col, cls]: Tok, spans: MatchSpans)}
  {#if !spans.length}
    <span lang="en" class={cls}>{text}</span>
  {:else}
    <span lang="en" class={cls}>
      {#each ej.splitTokenWithHighlights(text, col, spans) as seg, i (i)}
        {#if seg.hit}
          <mark class={seg.active ? MK_ACT : MK_DEF}>
            {seg.text}
          </mark>
        {:else}
          {seg.text}
        {/if}
      {/each}
    </span>
  {/if}
{/snippet}
{#snippet annContent(ann: ResolvedAnn, block: boolean)}
  {const sides = $derived(annSides(ann))}
  {const multi = $derived(sides.length > 1)}
  {const bm = $derived(block && multi)}
  <svelte:element this={bm ? "div" : "span"} class={bm ? B_GRID : "contents"}>
    {#each sides as [loc, lang, txt, loading, isSec] (loc)}
      {#if !block && multi && isSec}<span class="text-border" aria-hidden="true">|</span>{/if}
      <svelte:element this={bm ? "div" : "span"} class={sideCls(bm, multi, isSec)}>
        {#if multi}<span lang="en" class={block ? LOC_B : LOC_I}>{loc}</span>{/if}
        {#if txt != null}
          <svelte:element this={block ? "div" : "span"} {lang} class={txtCls(block, isSec)}>
            {txt}
          </svelte:element>
        {:else}
          <span lang={i18n.lang} class={missCls(block, loading)}>
            {#if loading}<Ic.LoaderCircle class="size-3 animate-spin" />{/if}{missTxt(loc, loading)}
          </span>
        {/if}
      </svelte:element>
    {/each}
  </svelte:element>
{/snippet}
{#snippet jsonTokens(pr: FmtLine, spans: MatchSpans, ann: ResolvedAnn | null, inlineAnn: boolean)}
  <div class="min-w-0 flex-1 whitespace-pre">
    {#each lineToks(pr, ann !== null) as t, i (i)}
      {#if t[3] && ann}
        <button {...hashBtnA(ann)}>
          {@render tok(t, spans)}
        </button>
      {:else}
        {@render tok(t, spans)}
      {/if}
    {/each}{#if inlineAnn && ann}
      <span class={INLINE_ANN}>
        {@render annContent(ann, false)}
      </span>
    {/if}
  </div>
{/snippet}
{#snippet jsonRow(rowIdx: number, exp: boolean)}
  {const rawEntry = $derived(proj.rows === null ? rowIdx : (proj.rows[rowIdx] ?? -1))}
  {#if rawEntry < 0}
    <div data-row-index={rowIdx} {@attach observeRow} class={GAP_ROW}>
      <span>⋯</span><span>{count(f.jsonHiddenLinesGap, -rawEntry)}</span>
    </div>
  {:else if activeContent}
    {const r = $derived(rowInfo(rawEntry))}
    {const showRowBorder = $derived(r.recDebut !== null && st.hl !== r.lineNo)}
    {const locDebut = $derived(r.recDebut?.kind === "localized" ? r.recDebut : null)}
    <div
      data-row-index={rowIdx}
      data-debut-seg={showRowBorder && locDebut ? String(locDebut.colorSeg) : undefined}
      data-debut-unloc={showRowBorder && r.recDebut?.kind === "unlocalized" ? "true" : undefined}
      style:--debut-mix={showRowBorder && locDebut ? `${locDebut.colorMixPct}%` : undefined}
      {@attach observeRow}
      class={cn(st.hl === r.lineNo ? ROW_HL : ROW_DEF, showRowBorder && "debut-row")}
    >
      <div class={cn(ROW_LN, r.inlineAnn ? "py-0.5" : "py-px")}>
        {#if eraIndex !== null}
          <span class="debut-gutter">
            {#if locDebut?.isOpening}
              <span
                lang="en"
                data-debut-seg={String(locDebut.colorSeg)}
                style:--debut-mix={`${locDebut.colorMixPct}%`}
                title={fmt(eraT.recordDebutTooltip, { version: locDebut.label })}
                class="debut-tag"
              >
                {locDebut.label}
              </span>
            {:else if r.recDebut?.kind === "unlocalized" && r.recDebut.isOpening}
              <span title={eraT.unlocalizedRecordTooltip} class="debut-tag debut-tag-unloc">—</span>
            {/if}
          </span>
        {/if}
        <button {...r.lnBtn}>{r.lineNo}</button>
        {@render jsonTokens(r.pr, r.spans, r.ann, r.inlineAnn)}
      </div>
      {#if showAnn && r.ann !== null && !r.inlineAnn}
        <div
          data-expanded={exp ? "true" : undefined}
          data-debut-gutter={eraIndex !== null ? "true" : undefined}
          style:--ann-indent={Math.min(r.pr.indent.length, 8)}
          class={ANN_BOX}
        >
          {@render annContent(r.ann, true)}
        </div>
      {/if}
    </div>
  {/if}
{/snippet}
{#snippet toolbar(exp: boolean)}
  {const findId = $derived(exp ? "excel-json-find-expanded" : "excel-json-find")}
  {const jumpId = $derived(exp ? "excel-json-jump-expanded" : "excel-json-jump")}
  {const expLbl = $derived(exp ? f.jsonExitExpand : f.jsonExpand)}
  {const ExpIcon = $derived(exp ? Minimize2 : Maximize2)}
  <div class="flex items-center gap-1.5 sm:hidden">
    <button
      type="button"
      aria-expanded={st.mobPanel === "find"}
      data-size="sm"
      data-variant={st.mobPanel === "find" ? "primary" : st.find ? "accent" : "subtle"}
      onclick={() => toggleMobPanel("find", jumpId)}
      class="ui-btn min-w-0 flex-1 px-2"
    >
      <Ic.Search class="size-3.5 shrink-0" /><span class="truncate">{f.jsonFind}</span>
    </button>
    <button
      type="button"
      aria-expanded={st.mobPanel === "jump"}
      data-size="sm"
      data-variant={st.mobPanel === "jump" ? "primary" : "subtle"}
      onclick={() => toggleMobPanel("jump", jumpId)}
      class="ui-btn shrink-0 px-2"
    >
      <Crosshair class="size-3.5 shrink-0" /><span>{cm.jump}</span>
    </button>
    {#if hasHashes}
      <button
        type="button"
        aria-pressed={showAnn}
        aria-label={f.jsonAnnotationsToggle}
        title={f.jsonAnnotationsToggle}
        data-size="sm"
        data-variant={showAnn ? "primary" : "subtle"}
        onclick={togAnn}
        class="ui-btn min-w-0 shrink px-2"
      >
        <MessageSquareText class="size-3.5 shrink-0" /><span class="truncate">
          {f.jsonAnnotationsToggle}
        </span>
      </button>
    {/if}
    {#if hasEraData}
      <button
        type="button"
        aria-pressed={st.eraMode}
        aria-label={eraT.toggle}
        title={eraT.toggle}
        data-size="sm"
        data-variant={st.eraMode ? "primary" : "subtle"}
        onclick={togEra}
        class="ui-btn shrink-0 px-2"
      >
        <Ic.Clock class="size-3.5 shrink-0" />
      </button>
    {/if}
    <button
      type="button"
      data-size="icon"
      data-variant="subtle"
      aria-label={expLbl}
      title={expLbl}
      onclick={(e) => setExpanded(!exp, exp ? null : e.currentTarget)}
      class="ui-btn shrink-0"
    >
      <ExpIcon class="size-4" />
    </button>
  </div>
  <div
    class={cn(
      "flex-col gap-1.5 sm:flex sm:flex-row sm:flex-wrap sm:items-center sm:gap-2",
      st.mobPanel === "none" ? "hidden sm:flex" : "flex",
    )}
  >
    <div
      class={cn(
        FIND_WRAP,
        searchErr !== null ? "sm:border-diff-del-border" : "sm:border-border",
        st.mobPanel !== "find" && "hidden sm:flex",
      )}
    >
      <div class={cn(FIND_ROW1, searchErr !== null ? "border-diff-del-border" : "border-border")}>
        <Ic.Search class="size-3.5 shrink-0 text-muted-foreground" />
        <label for={findId} class="sr-only">{f.jsonFindPlaceholder}</label>
        <input id={findId} {@attach bindFind} {...FIND_IN_A} {...findDyn} />
        {#if st.find}{@render UI.iconBtn(Ic.X, ctrl.clearInput, clearFind, "rounded-sm")}{/if}
      </div>
      <div class="flex flex-wrap items-center justify-between gap-1 sm:contents">
        <div class="flex items-center gap-0.5 sm:contents">
          {#each
            [
              ["cs", st.cs, f.jsonCaseSensitive, "Aa"],
              ["regex", st.regex, f.jsonRegex, ".*"],
            ] as const as [opt, pr, lbl, glyph] (opt)
          }
            <button {...togBtn(OPT_A, pr, "ghost", () => togOpt(opt), lbl)}>
              <span lang="en">{glyph}</span>
            </button>
          {/each}
          {#if queryActive && searchRes}
            <span class="mx-0.5 h-4 w-px shrink-0 bg-border" aria-hidden="true"></span>
            <span aria-live="polite" class={statC}>{matchStat}</span>
            {#each
              [
                [Ic.ArrowUp, f.jsonPrevMatch, -1],
                [Ic.ArrowDown, f.jsonNextMatch, 1],
              ] as const as [I, lbl, delta] (delta)
            }
              {@render UI.iconBtn(
                I,
                lbl,
                () => stepMatch(delta),
                "rounded-sm",
                !searchRes.totalMatches,
              )}
            {/each}
          {/if}
        </div>
        {#if queryActive && searchRes}
          <div class="sm:hidden">
            <UI.SegmentedToggle {...segMobA} ariaLabel={cm.viewsAria} {...SEG_MOB} />
          </div>
        {/if}
      </div>
    </div>
    <div class={cn(st.mobPanel === "jump" ? "flex" : "hidden sm:flex", "items-center")}>
      {@render jumpBar(st.jump, f.jumpPlaceholderJson, setJump, submitJump, !activeContent, jumpId)}
    </div>
    {#if hasHashes}
      <button {...annBtnA}><MessageSquareText class="size-3.5" />{f.jsonAnnotationsToggle}</button>
    {/if}
    {#if hasEraData}
      <button {...eraBtnA}><Ic.Clock class="size-3.5" />{eraT.toggle}</button>
    {/if}
    <button {...expBtnA(exp, expLbl)}><ExpIcon class="size-3.5" />{expLbl}</button>
  </div>
{/snippet}
{#snippet statusBar(exp: boolean)}
  <div class="ui-between border-t border-border-subtle pt-1.5 text-xs">
    <div class="ui-row min-w-0 flex-1">
      {#if exp}
        <span
          lang="en"
          class="max-w-full min-w-0 font-mono font-semibold break-words text-foreground"
        >
          {@render UI.camelWbr(filename)}
        </span>
        <span class="text-muted-foreground" aria-hidden="true">·</span>
      {/if}
      <span class="ui-meta">{lineCnt}</span>
      {#if isAnnLoading}
        <span class="inline-flex items-center gap-1 text-muted-foreground">
          <Ic.LoaderCircle class="size-3 animate-spin" />{cm.loading}
        </span>
      {:else if showAnn && (priAnnErr || secAnnErr)}
        <span class="inline-flex items-center gap-1.5 text-diff-del-foreground">
          <span>{fmt(cm.loadError, { target: f.jsonAnnotationsToggle })}</span>
          <button {...BTN} onclick={retryAll} class="font-medium underline hover:opacity-80">
            {ctrl.retry}
          </button>
        </span>
      {/if}
      {#if searchErr !== null}
        <span id={ERR_ID} role="alert" class={ERR_C}>{searchErr}</span>
      {/if}
      {#if st.hl !== null}
        <span class={JUMP_B} data-tone="primary" data-size="md">{jumpLbl}</span>
        {#if !exp}
          <UI.AppLink href={fileUrl({ view: "records", line: st.hl })} prefetch class={REC_LNK}>
            <Ic.LayoutList class="size-3.5" />{f.jsonOpenRecordView}
          </UI.AppLink>
        {/if}
      {/if}
    </div>
    {#if queryActive && searchRes}
      <div class="hidden shrink-0 sm:block">
        <UI.SegmentedToggle {...segA} ariaLabel={cm.viewsAria} {...SEG_S} />
      </div>
    {/if}
  </div>
{/snippet}
{#snippet eraBar(ei: era.ExcelEraIndex)}
  {const isSingle = $derived(ei.populatedPatchCount <= 1)}
  {const showChips = $derived(ei.majorGroups.length >= 2 || ei.unlocalizedRecords > 0)}
  <div class="flex flex-col gap-1.5 border-t border-border-subtle pt-1.5">
    <div class="flex flex-wrap items-center justify-between gap-1.5 text-xs">
      <div class="inline-flex min-w-0 flex-wrap items-center gap-1.5 text-muted-foreground">
        {#if isSingle && ei.singlePatchLabel !== null}
          <span class="inline-flex items-center gap-1 text-[11px]">
            <Ic.Clock class="size-3 shrink-0" />
            <span>
              {fmt(eraT.singlePatchSummary, {
                count: num(ei.localizedRecords),
                version: ei.singlePatchLabel,
              })}
            </span>
          </span>
        {:else}
          <span
            title={eraT.captionTooltip}
            class="inline-flex cursor-help items-center gap-1 text-[11px]"
          >
            <Ic.Clock class="size-3 shrink-0" />
            <span>{eraT.caption}</span>
            <Ic.Info class="size-3 shrink-0 text-muted-foreground/70" />
          </span>
        {/if}
        {#if activeEraFilter}
          <span
            class="ui-badge border-primary/35 bg-accent font-mono text-accent-foreground"
            data-size="xs"
          >
            <span>{eraFilterLabel}</span>
            <button
              type="button"
              onclick={clearEraFilter}
              aria-label={eraT.clearFilter}
              title={eraT.clearFilter}
              class="ml-0.5 inline-flex items-center hover:text-primary"
            >
              <Ic.X class="size-3" />
            </button>
          </span>
        {/if}
      </div>
      {#if showChips}
        <div class="flex flex-wrap items-center gap-1">
          <button
            type="button"
            aria-pressed={activeEraFilter === null}
            data-active={activeEraFilter === null ? "accent" : undefined}
            onclick={clearEraFilter}
            class="ui-toggle-chip h-5 px-1.5 text-[11px]"
          >
            {eraT.allEras}
          </button>
          {#if ei.majorGroups.length >= 2}
            {#each ei.majorGroups as g (g.major)}
              {const active = $derived(isMajorSel(g, activeEraFilter))}
              <button
                type="button"
                aria-pressed={active}
                data-active={active ? "accent" : undefined}
                onclick={() => onMajorClick(g)}
                class="ui-toggle-chip h-5 gap-1 px-1.5 font-mono text-[11px] tabular-nums"
              >
                <span lang="en">{g.label}</span>
                <span class="text-muted-foreground">{num(g.count)}</span>
              </button>
            {/each}
          {/if}
          {#if ei.unlocalizedRecords > 0}
            {const unlocActive = $derived(activeEraFilter?.kind === "unlocalized")}
            <button
              type="button"
              aria-pressed={unlocActive}
              data-active={unlocActive ? "accent" : undefined}
              title={fmt(eraT.unlocalizedTooltip, { count: num(ei.unlocalizedRecords) })}
              onclick={onUnlocClick}
              class="ui-toggle-chip h-5 gap-1 px-1.5 text-[11px] tabular-nums"
            >
              <span>{eraT.unlocalized}</span>
              <span class="font-mono text-muted-foreground">{num(ei.unlocalizedRecords)}</span>
            </button>
          {/if}
        </div>
      {/if}
    </div>
    {#if !isSingle && ei.buckets.length > 0}
      <div class="rounded-md border border-border-subtle bg-surface-subtle/50 px-1.5 pt-1.5 pb-1">
        <div role="group" aria-label={eraT.histogramAria} class="debut-hist-bars">
          {#each ei.buckets as b (b.seqIdx)}
            {const sel = $derived(isBarSel(b.seqIdx, activeEraFilter))}
            {const dim = $derived(activeEraFilter !== null && !sel)}
            {const tip = $derived(fmt(eraT.barTooltip, { version: b.label, count: num(b.count) }))}
            <button
              type="button"
              data-debut-seg={String(b.colorSeg)}
              style:--debut-mix={`${b.colorMixPct}%`}
              data-active={sel ? "true" : undefined}
              data-dimmed={dim ? "true" : undefined}
              data-zero={b.count === 0 ? "true" : undefined}
              aria-pressed={sel}
              aria-label={tip}
              title={tip}
              onclick={(e) => onBarClick(b.seqIdx, e)}
              class="debut-bar"
            >
              <span
                class="debut-bar-fill"
                style:--bar-h={`${era.computeEraBarHeightPct(b.count, ei.maxBucketCount)}%`}
              ></span>
            </button>
          {/each}
        </div>
        {#if ei.axisTicks.length > 0}
          <div lang="en" class="debut-axis">
            {#each ei.axisTicks as tickItem (tickItem.index)}
              <span
                style:--tick-x={`${tickItem.pct}%`}
                data-edge={
                  tickItem.index === 0
                    ? "start"
                    : tickItem.index === ei.buckets.length - 1
                      ? "end"
                      : undefined
                }
                class="debut-tick"
              >
                {tickItem.label}
              </span>
            {/each}
          </div>
        {/if}
      </div>
    {/if}
  </div>
{/snippet}
{#snippet viewerCard(exp: boolean)}
  <div class={exp ? CARD_E : CARD_I}>
    <div
      class={cn(
        "flex shrink-0 flex-col gap-1.5 border-b border-border bg-card px-2.5 py-1.5 sm:gap-2 sm:py-2",
        exp && "json-dlg-hdr",
      )}
    >
      {@render toolbar(exp)}
      {@render statusBar(exp)}
      {#if eraIndex !== null}{@render eraBar(eraIndex)}{/if}
      {#if combinedErr !== null}{@render UI.errorAlert(combinedErr, { compact: true })}{/if}
    </div>
    {#if !activeContent || !proj.rowCount}
      <div class="flex flex-1 flex-col items-center justify-center gap-2.5 p-8 text-center">
        {#if !activeContent && !isContentErr}
          <Ic.LoaderCircle class="size-5 animate-spin text-primary" />
          <span class="text-sm text-muted-foreground">{cm.loading}</span>
        {:else if isContentErr}
          <div class="flex items-center gap-2 text-sm text-diff-del-foreground">
            <Ic.CircleX class="size-4 shrink-0" />{fmt(cm.loadError, { target: f.tabJson })}
          </div>
          <button {...BTN} onclick={retryAll} class="ui-btn">
            <Ic.RotateCw class="size-3.5" />{ctrl.retry}
          </button>
        {:else if activeEraFilter && !queryActive}
          <h2 class="text-sm font-semibold text-foreground">{cm.emptyTitle}</h2>
          <p class="max-w-md text-xs text-muted-foreground">{eraT.emptyFilterBody}</p>
          <button {...BTN} onclick={clearEraFilter} class="ui-btn">{eraT.clearFilter}</button>
        {:else if queryActive}
          <h2 class="text-sm font-semibold text-foreground">{cm.emptyTitle}</h2>
          <p class="max-w-md text-xs text-muted-foreground">{f.jsonEmptyFilterBody}</p>
          <div class="flex flex-wrap items-center justify-center gap-2">
            <button {...BTN} onclick={clearFind} class="ui-btn">{f.filterClear}</button>
            {#if activeEraFilter}
              <button {...BTN} onclick={clearEraFilter} class="ui-btn">{eraT.clearFilter}</button>
            {/if}
          </div>
        {:else}
          <p class="max-w-md text-xs text-muted-foreground">{f.emptyTableBody}</p>
        {/if}
      </div>
    {:else}
      <div
        {@attach attachViewport}
        {@attach syncPendingScroll}
        onscroll={onVpScroll}
        class={cn(VP_C, exp && "json-dlg-vp")}
        style:--vp-w={vpW}
        style:--ln-digits={lnDigits}
      >
        <div style:--spacer-h={`${vpRange.physicalHeight}px`} class={SPACER_C}>
          <div style:--list-y={`${vpRange.firstRowPhysicalTop}px`} class={LIST_C}>
            {#each visibleRows as rowIdx (rowIdx)}{@render jsonRow(rowIdx, exp)}{/each}
          </div>
        </div>
      </div>
    {/if}
  </div>
{/snippet}

<div {@attach attC} {@attach attP} {@attach attS} {@attach syncInit} class="flex flex-col gap-2.5">
  {#if !st.expanded}{@render viewerCard(false)}{/if}
  <dialog
    {@attach syncExpandDialog}
    tabindex="-1"
    onclose={closeExp}
    aria-label={dlgLbl}
    class={DLG_CLS}
  >
    {#if st.expanded}{@render viewerCard(true)}{/if}
  </dialog>
</div>

<style>
  .debut-scope {
    --debut-s0: light-dark(oklch(0.46 0.16 278), oklch(0.73 0.15 278));
    --debut-s1: light-dark(oklch(0.48 0.16 238), oklch(0.74 0.14 238));
    --debut-s2: light-dark(oklch(0.47 0.13 172), oklch(0.75 0.13 172));
    --debut-s3: light-dark(oklch(0.54 0.16 70), oklch(0.79 0.14 78));
    --debut-s4: light-dark(oklch(0.51 0.19 25), oklch(0.74 0.17 25));
  }
  .debut-scope [data-debut-seg="0"] {
    --debut-color: color-mix(in oklab, var(--debut-s0), var(--debut-s1) var(--debut-mix, 0%));
  }
  .debut-scope [data-debut-seg="1"] {
    --debut-color: color-mix(in oklab, var(--debut-s1), var(--debut-s2) var(--debut-mix, 0%));
  }
  .debut-scope [data-debut-seg="2"] {
    --debut-color: color-mix(in oklab, var(--debut-s2), var(--debut-s3) var(--debut-mix, 0%));
  }
  .debut-scope [data-debut-seg="3"] {
    --debut-color: color-mix(in oklab, var(--debut-s3), var(--debut-s4) var(--debut-mix, 0%));
  }
  .debut-row {
    border-left-color: color-mix(in oklab, var(--debut-color) 75%, transparent);
  }
  .debut-row[data-debut-unloc="true"] {
    border-left-color: color-mix(in oklab, var(--border) 75%, transparent);
  }
  .debut-gutter {
    display: inline-flex;
    align-items: baseline;
    justify-content: flex-end;
    min-width: 2.75rem;
    flex-shrink: 0;
    user-select: none;
  }
  .debut-tag {
    display: inline-flex;
    align-items: center;
    border-radius: 0.25rem;
    border: 1px solid color-mix(in oklab, var(--debut-color) 32%, transparent);
    background-color: color-mix(in oklab, var(--debut-color) 14%, transparent);
    padding: 0 0.3125rem;
    font-family: var(--font-mono);
    font-size: 0.6875rem;
    font-weight: 500;
    line-height: 1.35;
    font-variant-numeric: tabular-nums;
    color: var(--debut-color);
    flex-shrink: 0;
    user-select: none;
  }
  .debut-tag-unloc {
    border-color: transparent;
    background-color: transparent;
    color: var(--muted-foreground);
    opacity: 0.55;
  }
  .debut-hist-bars {
    display: flex;
    align-items: flex-end;
    gap: 2px;
    height: 2.25rem;
    width: 100%;
    overflow-x: auto;
  }
  .debut-bar {
    display: flex;
    flex: 1 1 0%;
    min-width: 5px;
    height: 100%;
    align-items: flex-end;
    padding: 0;
    border: 0;
    background: transparent;
    cursor: pointer;
    border-radius: 2px;
    transition: background-color 120ms ease;
    &:hover {
      background-color: color-mix(in oklab, var(--debut-color) 16%, transparent);
    }
    &:focus-visible {
      outline: 2px solid var(--ring);
      outline-offset: -1px;
    }
  }
  .debut-bar-fill {
    display: block;
    width: 100%;
    height: var(--bar-h, 0%);
    min-height: 3px;
    border-radius: 2px 2px 0 0;
    background-color: color-mix(in oklab, var(--debut-color) 85%, transparent);
    transition:
      opacity 120ms ease,
      background-color 120ms ease;
  }
  .debut-bar[data-zero="true"] .debut-bar-fill {
    min-height: 2px;
    height: 2px;
    background-color: color-mix(in oklab, var(--border) 75%, transparent);
  }
  .debut-bar[data-dimmed="true"] .debut-bar-fill {
    opacity: 0.25;
  }
  .debut-bar[data-active="true"] {
    background-color: color-mix(in oklab, var(--debut-color) 18%, transparent);
    box-shadow: inset 0 -2px 0 var(--primary);
  }
  .debut-bar[data-active="true"] .debut-bar-fill {
    background-color: var(--debut-color);
    opacity: 1;
  }
  .debut-axis {
    position: relative;
    height: 0.875rem;
    margin-top: 0.1875rem;
    font-family: var(--font-mono);
    font-size: 0.625rem;
    line-height: 1;
    color: color-mix(in oklab, var(--muted-foreground) 80%, transparent);
    font-variant-numeric: tabular-nums;
    user-select: none;
  }
  .debut-tick {
    position: absolute;
    top: 0;
    left: var(--tick-x, 0%);
    transform: translateX(-50%);
    white-space: nowrap;
  }
  .debut-tick[data-edge="start"] {
    transform: translateX(0);
  }
  .debut-tick[data-edge="end"] {
    transform: translateX(-100%);
  }
  @media (forced-colors: active) {
    .debut-tag {
      border-color: ButtonText;
      color: CanvasText;
      background-color: Canvas;
    }
    .debut-tag-unloc {
      border-color: transparent;
    }
    .debut-row {
      border-left-color: ButtonText;
    }
    .debut-bar-fill {
      background-color: ButtonText;
      forced-color-adjust: none;
    }
    .debut-bar[data-active="true"] {
      outline: 2px solid Highlight;
      outline-offset: -1px;
    }
    .debut-bar[data-active="true"] .debut-bar-fill {
      background-color: Highlight;
    }
  }
  .json-ln {
    min-width: calc(var(--ln-digits, 3) * 1ch + 0.25ch);
  }
  .json-ann-box {
    --ann-left: calc(var(--ln-digits, 3) * 1ch + 0.25ch + var(--ann-indent, 0) * 1ch + 0.5rem);
    margin-left: var(--ann-left);
    width: calc(var(--vp-w, 320px) - var(--ann-left) - 0.75rem);
    max-width: calc(var(--vp-w, 320px) - 1rem);
  }
  .json-ann-box[data-debut-gutter="true"] {
    --ann-left: calc(var(--ln-digits, 3) * 1ch + 0.25ch + var(--ann-indent, 0) * 1ch + 3.5rem);
  }
  .json-dlg-hdr {
    padding-top: calc(0.5rem + env(safe-area-inset-top, 0px));
    padding-left: calc(0.625rem + env(safe-area-inset-left, 0px));
    padding-right: calc(0.625rem + env(safe-area-inset-right, 0px));
  }
  .json-dlg-vp {
    padding-bottom: calc(0.25rem + env(safe-area-inset-bottom, 0px));
    padding-left: env(safe-area-inset-left, 0px);
    padding-right: env(safe-area-inset-right, 0px);
  }
  @media (min-width: 40rem) {
    .debut-gutter {
      min-width: 3.25rem;
    }
    .json-ann-box {
      --ann-left: calc(var(--ln-digits, 3) * 1ch + 0.25ch + var(--ann-indent, 0) * 1ch + 1.25rem);
      margin-left: var(--ann-left);
      width: auto;
      max-width: min(48rem, calc(var(--vp-w, 640px) - var(--ann-left) - 1rem));
    }
    .json-ann-box[data-debut-gutter="true"] {
      --ann-left: calc(var(--ln-digits, 3) * 1ch + 0.25ch + var(--ann-indent, 0) * 1ch + 5rem);
    }
    .json-ann-box[data-expanded="true"] {
      max-width: min(64rem, calc(var(--vp-w, 640px) - var(--ann-left) - 1rem));
    }
  }
</style>
