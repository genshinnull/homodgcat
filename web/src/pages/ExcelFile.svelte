<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import { onDestroy } from "svelte";
  import type { Attachment } from "svelte/attachments";

  import ExcelJsonView from "@/components/excel/ExcelJsonView.svelte";
  import ExcelPageLayout, * as EP from "@/components/excel/ExcelPageLayout.svelte";
  import BilingualText, * as BT from "@/components/search/BilingualText.svelte";
  import PaginationBar, { pageSizeToggle } from "@/components/search/PaginationBar.svelte";
  import * as UI from "@/components/shared";
  import * as Ic from "@/components/shared/icons.ts";
  import type * as T from "@/generated/types";
  import { valueColorClass } from "@/lib/excel-format.ts";
  import { parseCanonicalJsonLine } from "@/lib/excel-json.ts";
  import * as exUrl from "@/lib/excel-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Channel, Locale } from "@/lib/search-url.ts";
  import { ClipboardCopy } from "@/lib/ui.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  type OpenH = (k: string) => void;
  const ACT_MONO =
    "archival-action border-border-subtle font-mono font-normal text-muted-foreground";
  const FLD_CODE = "archival-code rounded-md py-0.5 text-xs font-medium text-code-key";
  const HASH_BTN =
    "archival-code ui-hit-expand inline-flex items-center rounded-md bg-card py-0.5 text-xs transition-colors hover:border-primary/50 hover:text-primary";
  const RAW_SUM =
    "flex cursor-pointer items-center justify-between gap-2 px-4 py-2 text-xs font-medium text-muted-foreground transition-colors hover:bg-muted/60 hover:text-foreground focus-visible:-outline-offset-2";
  const RAW_DET = "details-disclosure border-t border-border-subtle bg-surface-subtle/60";
  const RAW_HDR = "flex justify-end border-b border-border-subtle bg-surface-subtle/50 px-3 py-1.5";
  const LINE_NO =
    "raw-ln mr-1.5 inline-block text-right text-muted-foreground/60 tabular-nums select-none sm:mr-3";
  const JUMP_BADGE = "ui-badge border-primary/35 bg-accent font-mono text-accent-foreground";
  const HASH_CP = { variant: "ghost", class: "rounded-sm", ms: 1600 } as const;
  const RAW_CP_C = "px-2 text-xs font-medium";
  const RAW_CP = { variant: "subtle", size: "xs", ms: 1600, class: RAW_CP_C } as const;
  const BI_A = { primaryRubies: [] as const, showLocaleHeaders: true, collapsible: true };
  const LM = "ui-link ui-meta ui-hit-expand inline-flex items-center justify-center";
  const ROW_C = "ui-stack-sm px-4 py-3";
  const ROW_HL = `${ROW_C} border-l-2 border-l-primary bg-excel-highlight/55`;
  const SEC_COL = "ui-bilingual-split flex min-w-0 flex-col gap-0.5 md:gap-1";

  let p: T.ExcelFilePageProps = $props();
  const cb = new ClipboardCopy();
  onDestroy(cb.dispose);
  const { fmt, num, count } = i18n;
  const s = $derived(p.state);
  const isJson = $derived(s.view === "json");
  const data = $derived(p.records_data);
  const cm = $derived(i18n.t.common);
  const f = $derived(i18n.t.excel.file);
  let live = $derived.by(() => {
    void `${p.filename}:${s.channel}`;
    return isJson
      ? { line: s.line, q: s.q, cs: s.cs, regex: s.regex }
      : { line: null as number | null, q: "", cs: false, regex: false };
  });
  let expanded = $derived.by(() => (void p.filename, void s.view, false));
  let toolsOpen = $derived.by(() => (void p.filename, false));
  let secondaryLoading = $state(false);
  let qIn = $derived(s.q);
  let jumpIn = $derived(s.record !== null ? `#${s.record}` : s.line !== null ? `L${s.line}` : "");
  let expandedRaw = $derived.by<Record<string, boolean>>(
    () => (void p.filename, void data?.page, void data?.query, {}),
  );
  const activeLine = $derived(isJson ? (live.line ?? s.line) : (data?.highlight_line ?? s.line));
  const priLang = $derived(BT.localeLang(data?.locale ?? s.locale));
  const secLocale = $derived(data?.secondary_locale ?? null);
  const isNewTable = $derived(data?.diff?.change_kind === "added");
  const records = $derived(data?.records ?? []);
  const curPage = $derived(data?.page ?? s.page);
  const curLimit = $derived(data?.limit ?? s.limit);
  const isF = $derived((data?.query ?? "").trim().length > 0);
  const targetRecIdx = $derived(
    data?.highlight_record_index != null
      ? records.findIndex((rec) => rec.record_index === data.highlight_record_index)
      : -1,
  );
  const summaryText = $derived.by(() => {
    if (!data) return "";
    const start = records.length ? (curPage - 1) * curLimit + 1 : 0;
    const end = records.length ? start + records.length - 1 : 0;
    const rng = { start: num(start), end: num(end) };
    const matched = num(data.matched_total);
    if (isF) {
      const tpl = data.matched_capped ? f.matchedCappedSummary : f.matchedSummary;
      return fmt(tpl, { ...rng, matched });
    }
    if (!records.length) return "";
    const tl =
      data.highlight_record_index != null &&
      data.matched_total === 1 &&
      !records[0]?.text_fields?.length;
    const loc = !tl && data.matched_total < data.total_records;
    return fmt(loc ? f.resultsSummaryLocalized : f.resultsSummary, {
      ...rng,
      ...(loc ? { localized: matched, total: num(data.total_records) } : { total: matched }),
    });
  });
  const { channel, locale, secondary_locale: secondaryLocale } = $derived(s);
  const base = $derived({ channel, locale, secondaryLocale });
  const recUrl = (ov: Parameters<typeof exUrl.buildExcelFileUrl>[1] = {}) =>
    exUrl.buildExcelFileUrl(p.filename, { ...base, view: "records", limit: s.limit, ...ov });
  const buildPageUrl = (pg: number) => recUrl({ q: s.q, page: pg });
  const jHref = (ln: number) => recUrl({ view: "json", line: ln, limit: undefined });
  const clrF = () => ((qIn = ""), router.get(recUrl()));
  const setQ = (v: string) => (qIn = v);
  const subQ = () => router.get(recUrl({ q: qIn.trim(), page: 1 }));
  const setJ = (v: string) => (jumpIn = v);
  const setLim = (l: number) =>
    router.get(recUrl({ q: s.q, line: s.line, record: s.record, page: 1, limit: l }));
  const submitJump = (e: SubmitEvent) => {
    e.preventDefault();
    const t = exUrl.parseJumpInput(jumpIn, { defaultBare: "record" });
    if (t)
      router.get(
        recUrl(
          t.kind === "line" ? { line: t.line, record: null } : { line: null, record: t.recordId },
        ),
      );
  };
  const scrollTarget: Attachment<HTMLElement> = (node) => {
    void data?.highlight_line;
    void data?.highlight_record_index;
    if (typeof window === "undefined") return;
    let f2 = 0;
    const go = () => node.scrollIntoView({ block: "center", behavior: "auto" });
    const f1 = requestAnimationFrame(() => (f2 = requestAnimationFrame(go)));
    return () => (cancelAnimationFrame(f1), cancelAnimationFrame(f2));
  };
  const nav = (
    o: { channel?: Channel; locale?: Locale; secondaryLocale?: Locale | null },
    keep = true,
  ) => {
    const line = isJson ? activeLine : s.line;
    const record = isJson && activeLine !== null ? null : s.record;
    const k = keep ? { line, record, page: s.q.trim() ? 1 : s.page } : {};
    const jq = isJson
      ? { q: live.q, cs: live.cs, regex: live.regex }
      : { q: s.q, cs: false, regex: false };
    const sl = o.secondaryLocale !== undefined ? o.secondaryLocale : secondaryLocale;
    const ch = { channel: o.channel ?? channel, locale: o.locale ?? locale, secondaryLocale: sl };
    const u = exUrl.buildExcelFileUrl(p.filename, {
      ...ch,
      view: s.view,
      ...jq,
      ...k,
      limit: s.limit,
    });
    const isSecToggle =
      o.secondaryLocale !== undefined && o.locale === undefined && o.channel === undefined;
    if (isSecToggle) secondaryLoading = true;
    router.get(
      u,
      {},
      isSecToggle
        ? {
            preserveState: true,
            preserveScroll: true,
            onFinish: () => (secondaryLoading = false),
          }
        : undefined,
    );
  };
  const onCh = (ch: Channel) => nav({ channel: ch }, false);
  const onLoc = (loc: Locale) =>
    nav({ locale: loc, secondaryLocale: s.secondary_locale ? BT.flipLocale(loc) : null });
  const onSec = () => nav({ secondaryLocale: s.secondary_locale ? null : BT.flipLocale(s.locale) });
  const rawCopyP = (rec: T.ExcelRecordView) =>
    BT.copyProps(cb, `raw-json:${rec.record_index}`, rec.raw_json ?? "", f.copyJson, {
      ...RAW_CP,
      displayText: f.copyJson,
      copiedDisplayText: cm.copied,
    });
  const biP = (fld: T.ExcelRecordTextField, sc: string) => ({
    ...BI_A,
    primaryLocale: data!.locale,
    primaryText: fld.text!,
    secondaryLocale: secLocale!,
    secondary:
      fld.secondary_text == null
        ? null
        : BT.makeSecondary(fld.secondary_text, { doc_id: fld.secondary_doc_id ?? 0 }),
    copy: [cb, `txt:${sc}`, 1600] as const,
  });
  const hashCp = (sc: string, k: string) =>
    BT.copyProps(cb, `hash:${sc}`, k, i18n.t.search.results.copyKey, HASH_CP);
  const txtCp = (sc: string, t: string) =>
    BT.localeCopy(cb, `txt:${sc}`, data!.locale, t, { ms: 1600 });
  const togRaw = (k: string, cur: boolean) => (e: Event & { currentTarget: HTMLDetailsElement }) =>
    cur !== e.currentTarget.open && (expandedRaw = { ...expandedRaw, [k]: e.currentTarget.open });
  const cardC = (isTarget: boolean, idx: number) =>
    cn(
      "ui-card",
      isTarget && "border-primary ring-2 ring-ring/35",
      idx >= 8 && (targetRecIdx < 0 || idx > targetRecIdx) && "deferred-card",
    );
  const emptyO = (out: boolean) => ({
    title: out ? fmt(cm.pageOutOfRange, { page: num(curPage) }) : cm.emptyTitle,
    message: out
      ? fmt(cm.viewHasTotal, { items: count(f.metaRecords, data!.matched_total) })
      : isF
        ? f.emptyRecordsBody
        : data!.total_records > 0
          ? f.emptyLocalizedTableBody
          : f.emptyTableBody,
    actionLabel: out ? cm.backToFirstPage : isF ? f.filterClear : undefined,
    actionHref: out ? buildPageUrl(1) : undefined,
    onAction: !out && isF ? clrF : undefined,
  });
  const jv1 = $derived({
    filename: p.filename,
    shortSha: p.bundle.short_sha,
    state: s,
    versions: p.versions,
  });
  const jv2 = $derived({ meta: p.file_meta!, error: p.error });
  const jvCb = {
    onHighlightLineChange: (line: number | null) => (live = { ...live, line }),
    onSearchStateChange: (q: string, cs: boolean, regex: boolean) =>
      (live = { ...live, q, cs, regex }),
    onExpandedChange: (v: boolean) => (expanded = v),
  };
  const epH = { onChannelSwitch: onCh, onLocaleSwitch: onLoc, onSecondaryToggle: onSec };
  const ep1 = $derived({ page: p, activeTab: s.view, meta: data ?? p.file_meta });
  const ep2 = $derived({ highlightLine: activeLine, recordsLimit: s.limit, stacked: expanded });
  const sq = $derived(s.view === "records" ? s.q : "");
  const jb = (i: number, l: number) => fmt(f.jumpedToRecord, { index: num(i), line: num(l) });
  const jumpBadge = $derived(
    data?.highlight_record_index != null && data.highlight_line != null
      ? jb(data.highlight_record_index, data.highlight_line)
      : "",
  );
  const phLoc = $derived(data ? (secLocale ? `${data.locale}/${secLocale}` : data.locale) : "");
  const ph = $derived(phLoc ? fmt(f.filterPlaceholderText, { locale: phLoc }) : "");
</script>

{#snippet textOrUnresolved(
  text: string | null | undefined,
  lang: string,
  loc: string,
  inheritColor = false,
)}
  {#if text != null}
    <div {lang} class={cn("ui-prose", inheritColor && "text-inherit")}>{text}</div>
  {:else}
    <p class="ui-italic-note">{fmt(f.unresolvedHash, { locale: loc })}</p>
  {/if}
{/snippet}
{#snippet fieldRow(rec: T.ExcelRecordView, fld: T.ExcelRecordTextField, openH: OpenH)}
  {const isTarget = $derived(data?.highlight_line === fld.line)}
  {const scope = $derived(`${rec.record_index}:${fld.line}:${fld.text_key}`)}
  {const jl = $derived(`L${fld.line} — ${f.tabJson}`)}
  {const hTip = $derived(fmt(f.jsonOpenHashHistory, { hash: fld.text_key }))}
  <div {@attach isTarget ? scrollTarget : undefined} class={isTarget ? ROW_HL : ROW_C}>
    <div class="ui-between">
      <div class="ui-row-sm min-w-0">
        <code lang="en" class={FLD_CODE}>{fld.field}</code>
        {#if rec.change_kind === "modified"}
          {@render UI.changeBadge(fld.change_kind, "px-1.5")}
        {/if}
        <button type="button" onclick={() => openH(fld.text_key)} title={hTip} class={HASH_BTN}>
          <span lang="en">#{fld.text_key}</span>
        </button>
        {@render UI.copyBtn(hashCp(scope, fld.text_key))}
        <UI.AppLink href={jHref(fld.line)} prefetch aria-label={jl} title={jl} class={LM}>
          L{fld.line}
        </UI.AppLink>
      </div>
      <div class="flex shrink-0 items-center gap-1.5">
        {#if !secLocale && fld.text != null && data}
          {@render UI.copyBtn(txtCp(scope, fld.text))}
        {/if}
        {@render UI.historyBtn(() => openH(fld.text_key))}
      </div>
    </div>
    {#if secLocale && fld.text != null && data}
      <BilingualText {...biP(fld, scope)} />
    {:else if secLocale && data}
      <div class="grid gap-2 md:grid-cols-2 md:gap-0">
        {#each
          [
            [data.locale, priLang, null, false],
            [secLocale, BT.localeLang(secLocale), fld.secondary_text, true],
          ] as const as [loc, lang, txt, isSec] (loc)
        }
          <div class={isSec ? SEC_COL : "flex min-w-0 flex-col gap-0.5 md:gap-1 md:pr-4"}>
            <span lang="en" class="ui-meta font-medium">{loc}</span>
            {@render textOrUnresolved(txt, lang, loc, isSec)}
          </div>
        {/each}
      </div>
    {:else if data}
      {@render textOrUnresolved(fld.text, priLang, data.locale)}
    {/if}
  </div>
{/snippet}
{#snippet rawJsonPanel(rec: T.ExcelRecordView)}
  {const rawKey = $derived(`raw-${rec.record_index}-${rec.start_line}`)}
  {const isOpen = $derived(!!expandedRaw[rawKey])}
  {const otherN = $derived(rec.other_field_count ?? 0)}
  {const rawLines = $derived((rec.raw_json ?? "").split("\n"))}
  {const lnDigits = $derived(Math.max(2, String(rec.start_line + rawLines.length - 1).length))}
  <details open={isOpen} ontoggle={togRaw(rawKey, isOpen)} class={RAW_DET}>
    <summary class={RAW_SUM}>
      <span class="inline-flex items-center gap-1.5">
        <Ic.ChevronRight class="details-disclosure-chevron size-3.5 shrink-0" />
        <Ic.Braces class="size-3.5 shrink-0" />
        {otherN > 0 ? count(f.rawJsonToggle, otherN) : f.rawJsonTogglePlain}
      </span>
    </summary>
    {#if isOpen}
      <div class="relative border-t border-border-subtle bg-card">
        <div class={RAW_HDR}>{@render UI.copyBtn(rawCopyP(rec))}</div>
        <div class="overflow-x-auto px-1.5 py-2 sm:px-3 sm:py-2.5">
          <pre
            lang="en"
            style:--ln-digits={lnDigits}
            class="font-mono text-xs leading-relaxed"
          >{#each rawLines as rawLine, off (`raw-${rec.record_index}-${off}`)}{const p =
                $derived(parseCanonicalJsonLine(rawLine))}<span class="block"
                ><span class={LINE_NO}>{rec.start_line + off}</span><span>{p.indent}</span
                >{#if p.keyToken !== null}<span class="text-code-key">{p.keyToken}</span><span
                    class="text-muted-foreground">{p.colon}</span
                  >{/if}<span class={valueColorClass(p.valueKind)}>{p.valueToken}</span><span
                  class="text-muted-foreground">{p.trailingComma}</span
                ></span
              >{/each}</pre>
        </div>
      </div>
    {/if}
  </details>
{/snippet}
{#snippet recordCard(rec: T.ExcelRecordView, idx: number, openH: OpenH)}
  {const isTarget = $derived(data?.highlight_record_index === rec.record_index)}
  {const fields = $derived(rec.text_fields ?? [])}
  {const scrollRec = $derived(isTarget && !fields.some((fld) => data?.highlight_line === fld.line))}
  <article {@attach scrollRec ? scrollTarget : undefined} class={cardC(isTarget, idx)}>
    <div class={cn("ui-card-hdr", isTarget && "bg-excel-highlight")}>
      <div class="ui-row">
        {@render EP.recordHeading(rec.record_id, data?.id_field ?? "id", rec.record_index, true)}
        {#if !isNewTable}{@render UI.changeBadge(rec.change_kind)}{/if}
      </div>
      <div class="ui-row-sm">
        {#if isF}
          <UI.AppLink href={recUrl({ line: rec.start_line })} prefetch class={ACT_MONO}>
            {fmt(f.inFullTableLink, { line: num(rec.start_line) })}
          </UI.AppLink>
        {/if}
        <UI.AppLink href={jHref(rec.start_line)} prefetch class={ACT_MONO}>
          L{num(rec.start_line)}–L{num(rec.end_line)} JSON<Ic.ArrowUpRight class="size-3" />
        </UI.AppLink>
      </div>
    </div>
    <div class="flex flex-col divide-y divide-border-subtle">
      {#if !fields.length}
        <p class="ui-italic-note px-4 py-3">{f.noLocalizedFields}</p>
      {:else}
        {#each fields as fld (`fld-${rec.record_index}-${fld.line}-${fld.text_key}`)}
          {@render fieldRow(rec, fld, openH)}
        {/each}
      {/if}
    </div>
    {@render rawJsonPanel(rec)}
  </article>
{/snippet}
{#snippet body(openH: OpenH, historyOpen: boolean)}
  {#if isJson && p.file_meta !== null}
    <ExcelJsonView {...jv1} {...jv2} {historyOpen} onOpenHistory={openH} {...jvCb} />
  {:else if data !== null}
    {const out = $derived(!records.length && data.matched_total > 0 && curPage > 1)}
    <div class="ui-stack">
      <div class="ui-panel gap-2.5 p-3 sm:gap-3 sm:p-3.5">
        <div class="flex flex-col gap-2.5 lg:flex-row lg:items-center">
          {@render EP.excelFilterForm(qIn, setQ, ph, subQ, isF ? clrF : null)}
          <div class="hidden h-6 w-px shrink-0 bg-border lg:block" aria-hidden="true"></div>
          <div class={cn(toolsOpen ? "flex" : "hidden sm:flex", "items-center")}>
            {@render EP.jumpBar(jumpIn, f.jumpPlaceholderRecords, setJ, submitJump)}
          </div>
        </div>
        <div class="ui-between border-t border-border-subtle pt-2 text-xs sm:pt-2.5">
          <div class="ui-row min-w-0 flex-1 text-muted-foreground">
            {#if summaryText}
              <span class={isF ? "font-medium text-foreground" : undefined}>{summaryText}</span>
            {/if}
            {#if jumpBadge}
              <span class={JUMP_BADGE} data-tone="primary" data-size="md">{jumpBadge}</span>
            {/if}
          </div>
          <button
            type="button"
            aria-expanded={toolsOpen}
            onclick={() => (toolsOpen = !toolsOpen)}
            data-size="sm"
            data-variant={toolsOpen ? "accent" : "subtle"}
            class="ui-btn shrink-0 sm:hidden"
          >
            <Ic.SlidersHorizontal class="size-3.5" />{f.toolsToggle}
          </button>
          <div
            class={cn(
              toolsOpen ? "flex w-full justify-end pt-1 sm:w-auto sm:pt-0" : "hidden sm:flex",
            )}
          >
            {@render pageSizeToggle([25, 50], s.limit, setLim)}
          </div>
        </div>
      </div>
      {#if p.error !== null}{@render UI.errorAlert(p.error)}{/if}
      {#if !records.length}
        {@render UI.emptyState(emptyO(out))}
      {:else}
        <div class="flex flex-col gap-3">
          {#each records as rec, idx (`rec-${p.filename}-${rec.record_index}-${rec.start_line}`)}
            {@render recordCard(rec, idx, openH)}
          {/each}
        </div>
      {/if}
      {#if data.matched_total > curLimit}
        <PaginationBar page={curPage} total={data.matched_total} limit={curLimit} {buildPageUrl} />
      {/if}
    </div>
  {/if}
{/snippet}

<ExcelPageLayout {...ep1} {...ep2} searchQuery={sq} {secondaryLoading} {...epH} children={body} />

<style>
  .raw-ln {
    min-width: calc(var(--ln-digits, 3) * 1ch + 0.5ch);
  }
</style>
