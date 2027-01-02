<script lang="ts">
  import { router } from "@inertiajs/svelte";

  import ExcelPageLayout, * as EP from "@/components/excel/ExcelPageLayout.svelte";
  import BilingualText, * as BT from "@/components/search/BilingualText.svelte";
  import DiffView from "@/components/search/DiffView.svelte";
  import PaginationBar, { pageSizeToggle } from "@/components/search/PaginationBar.svelte";
  import * as UI from "@/components/shared";
  import * as Ic from "@/components/shared/icons.ts";
  import type * as T from "@/generated/types";
  import { reconstructTextFromDiffBlocks as recText } from "@/lib/excel-json.ts";
  import * as exUrl from "@/lib/excel-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Channel, Locale } from "@/lib/search-url.ts";
  import type { DiffBlock } from "@/lib/text-render.ts";
  import { cn } from "@/lib/utils.ts";

  type CK = exUrl.ExcelChangeKind;
  type ChangedField = T.AddedExcelField | T.RemovedExcelField | T.ModifiedExcelField;
  type AnyField = T.UnchangedExcelField | ChangedField;
  type Sec = {
    text: T.SecondaryText | null;
    diff: readonly DiffBlock[];
    removed: boolean;
    changeKind: CK | null;
  };
  type OpenH = (k: string) => void;
  const NO_SEC: Sec = { text: null, diff: [], removed: false, changeKind: null };
  const FLD_CODE = "archival-code rounded-md py-0.5 text-xs font-medium break-words text-code-key";
  const CTX_STRIP =
    "flex flex-col gap-1.5 border-b border-border-subtle bg-surface-subtle/50 px-4 py-2.5 text-xs md:py-2";
  const ACT_REC = "archival-action border-border-subtle";
  const ACT_MONO = `${ACT_REC} font-mono font-normal text-muted-foreground`;
  const FLD_CHIP =
    "ui-toggle-chip h-auto min-h-6 border-border-subtle bg-surface-subtle px-2 py-0.5 sm:h-6";
  const BOX_ADD = "rounded-lg border border-diff-add-border/70 bg-diff-add/35 px-3 py-2";
  const BOX_DEL = "rounded-lg border border-diff-del-border/70 bg-diff-del/35 px-3 py-2";
  const PRI_A = { prefetch: true, "data-variant": "primary", class: "ui-btn px-3" } as const;
  const SUB_C = "ui-btn border-border px-3";
  function secOf(fld: AnyField): Sec {
    const s = fld.secondary;
    if (!s) return NO_SEC;
    const raw = s.kind === "modified" ? recText(s.diff, "new") : s.kind === "removed" ? "" : s.text;
    const diff: readonly DiffBlock[] =
      s.kind === "modified"
        ? s.diff
        : s.kind === "removed"
          ? [{ kind: "delete", text: s.text }]
          : [];
    const changeKind: CK | null = s.kind === "unchanged" ? null : s.kind;
    return { text: BT.makeSecondary(raw), diff, removed: s.kind === "removed", changeKind };
  }

  let p: T.ExcelDiffPageProps = $props();
  const { fmt, num, count } = i18n;
  const qs = $derived(p.state);
  let qIn = $derived(qs.q);
  let toolsOpen = $derived.by(() => (void p.filename, false));
  let secondaryLoading = $state(false);
  let viewMode = $state<UI.DiffViewMode>("diff");
  const cm = $derived(i18n.t.common);
  const d = $derived(i18n.t.excel.diff);
  const f = $derived(i18n.t.excel.file);
  const priLang = $derived(BT.localeLang(qs.locale));
  const secLocale = $derived<Locale | null>(p.diff?.secondary_locale ?? qs.secondary_locale);
  const secLang = $derived(BT.localeLang(secLocale));
  const counterpart = $derived(BT.flipLocale(qs.locale));
  const win = $derived.by(() => {
    const from = exUrl.resolveExcelDiffFromVersion(qs.channel, p.diff?.from_version, p.bundle);
    const to =
      p.diff?.to_version ?? (qs.channel === "BETA" ? p.bundle.latest_beta : p.bundle.latest_rel);
    return from && to ? `${from} → ${to}` : "";
  });
  const isNewTable = $derived(p.diff?.counts.change_kind === "added");
  const records = $derived(p.diff?.records ?? []);
  const fieldSummaries = $derived(p.diff?.field_summaries ?? []);
  const totalRecords = $derived(p.diff?.total_records ?? records.length);
  const hasAnyMod = $derived(
    records.some((r) =>
      (r.fields ?? []).some((fl) => fl.kind === "modified" || fl.secondary?.kind === "modified"),
    ),
  );
  const rangeStart = $derived(records.length ? (qs.page - 1) * qs.limit + 1 : 0);
  const mkK = (value: CK, n: number, tone: "mod" | "add" | "del") =>
    n > 0 || qs.kind === value ? [{ value, label: UI.parenCount(cm[value], n), tone }] : [];
  const kOpts = $derived.by<readonly UI.FilterPillOption<CK | null>[]>(() => {
    const c = p.diff?.counts;
    if (!c) return [];
    const total = c.added_records + c.modified_records + c.removed_records;
    return [
      { value: null, label: UI.parenCount(i18n.t.dialogue.families.all, total) },
      ...mkK("modified", c.modified_records, "mod"),
      ...mkK("added", c.added_records, "add"),
      ...mkK("removed", c.removed_records, "del"),
    ];
  });
  const base = $derived({
    channel: qs.channel,
    locale: qs.locale,
    secondaryLocale: qs.secondary_locale,
  });
  const buildDiffHref = (
    patch: Parameters<typeof exUrl.buildExcelDiffUrl>[1] = {},
    keep = true,
  ) => {
    const cur = keep
      ? { kind: qs.kind, field: qs.field, q: qs.q, limit: qs.limit, page: qs.page }
      : {};
    return exUrl.buildExcelDiffUrl(p.filename, { ...base, ...cur, ...patch });
  };
  const go = (patch: Parameters<typeof exUrl.buildExcelDiffUrl>[1], keep = true) =>
    void router.get(buildDiffHref(patch, keep));
  const buildFileHref = (view: "records" | "json", line?: number) =>
    exUrl.buildExcelFileUrl(p.filename, { ...base, view, line });
  const clear = () => ((qIn = ""), go({ kind: null, field: null, q: "", page: 1 }));
  const onCh = (ch: Channel) => go({ channel: ch }, false);
  const onLoc = (loc: Locale) =>
    go({ locale: loc, secondaryLocale: qs.secondary_locale ? BT.flipLocale(loc) : null, page: 1 });
  const onSec = () => {
    secondaryLoading = true;
    router.get(
      buildDiffHref({ secondaryLocale: qs.secondary_locale ? null : counterpart, page: qs.page }),
      {},
      {
        preserveState: true,
        preserveScroll: true,
        onFinish: () => (secondaryLoading = false),
      },
    );
  };
  const setQ = (v: string) => (qIn = v);
  const subQ = () => go({ q: qIn.trim(), page: 1 });
  const onKind = (k: CK | null) => go({ kind: k, page: 1 });
  const buildPageUrl = (pg: number) => buildDiffHref({ page: pg });
  const ctxHBtn = (k: string, openH: OpenH) => {
    const l = fmt(f.jsonOpenHashHistory, { hash: k });
    return {
      type: "button" as const,
      onclick: () => openH(k),
      "aria-label": l,
      title: l,
      class: "ui-link ui-meta-xs ui-hit-expand inline-flex items-center sm:order-last",
    };
  };
  const cpHref = $derived(
    buildDiffHref(
      { locale: counterpart, secondaryLocale: qs.secondary_locale ? qs.locale : null },
      false,
    ),
  );
  const noChgTitle = $derived.by(() => {
    const t = fmt(d.emptyNoChangesNoWindow, { locale: qs.locale });
    return win ? UI.paren(t, win) : t;
  });
  const modBiP = (fld: T.ModifiedExcelField, latest: string, sec: Sec) => {
    const a = { primaryLocale: qs.locale, primaryText: latest, secondaryLocale: secLocale! };
    const b = { secondary: sec.text, secondaryChangeKind: sec.changeKind, showLocaleHeaders: true };
    const c =
      viewMode === "diff"
        ? { primaryDiff: fld.diff, secondaryDiffOverride: sec.diff }
        : { primaryRubies: [] as const, collapsible: false };
    return { ...a, ...b, ...c };
  };
  const fcA = (fs: T.ExcelFieldDiffSummary | null, sel: boolean) => ({
    type: "button" as const,
    "aria-pressed": sel,
    "data-active": sel ? "accent" : undefined,
    onclick: () => go({ field: fs && !sel ? fs.field : null, page: 1 }),
    class: cn(FLD_CHIP, fs ? "font-mono" : "text-muted-foreground hover:text-foreground"),
  });
  const cpText = (cp: T.ExcelDiffCounts) =>
    fmt(d.switchCounterpart, {
      locale: counterpart,
      added: num(cp.added_records),
      modified: num(cp.modified_records),
      removed: num(cp.removed_records),
    });
  const emptyCfg = (out: boolean) => ({
    title: out ? fmt(cm.pageOutOfRange, { page: num(qs.page) }) : cm.emptyFiltered,
    message: out ? fmt(cm.viewHasTotal, { items: count(f.metaRecords, totalRecords) }) : undefined,
    actionLabel: out ? cm.backToFirstPage : cm.clearFilters,
    actionHref: out ? buildDiffHref({ page: 1 }) : undefined,
    onAction: out ? undefined : clear,
  });
  const hasF = $derived(qs.kind !== null || qs.field !== null || qs.q.trim().length > 0);
  const ph = $derived(
    fmt(d.filterPlaceholder, { locale: secLocale ? `${qs.locale}/${secLocale}` : qs.locale }),
  );
  const resText = $derived(
    fmt(d.resultsCount, {
      start: num(rangeStart),
      end: num(rangeStart + records.length - 1),
      total: num(totalRecords),
    }),
  );
  const epH = { onChannelSwitch: onCh, onLocaleSwitch: onLoc, onSecondaryToggle: onSec };
  const epM = $derived({ page: p, activeTab: "diff" as const, meta: p.file_meta });
</script>

{#snippet twoCol(priTxt: string, secLoc: Locale, sec: Sec, showDiff: boolean)}
  {const notice = $derived(
    sec.removed ? d.removedSecondaryNotice : i18n.t.search.results.noSecondary,
  )}
  <div class="grid gap-2 md:grid-cols-2 md:gap-0">
    <div class="flex min-w-0 flex-col gap-0.5 md:gap-1 md:pr-4">
      <span lang="en" class="ui-meta font-medium">{qs.locale}</span>
      <div lang={priLang} class="ui-prose">{priTxt}</div>
    </div>
    <div class="ui-bilingual-split flex min-w-0 flex-col gap-0.5 md:gap-1">
      <div class="flex items-center gap-1.5">
        <span lang="en" class="ui-meta font-medium">{secLoc}</span>
        {@render UI.changeBadge(sec.changeKind, "px-1.5")}
      </div>
      {#if showDiff}
        <DiffView blocks={sec.diff} text={sec.text?.text} lang={secLang} />
      {:else if sec.removed || !sec.text}
        <p class="ui-italic-note">{fmt(notice, { locale: secLoc })}</p>
      {:else}
        <div lang={secLang} class="ui-prose text-inherit">{sec.text.text}</div>
      {/if}
    </div>
  </div>
{/snippet}
{#snippet fieldRow(rec: T.ExcelDiffRecord, fld: ChangedField, openH: OpenH)}
  {const hKey = $derived(fld.kind === "modified" ? fld.new_text_key : fld.text_key)}
  {const sec = $derived(secOf(fld))}
  {const chgKey = $derived(fld.kind === "modified" && fld.old_text_key !== fld.new_text_key)}
  <div class="ui-stack-sm px-4 py-3">
    <div class="ui-between">
      <div class="ui-row-sm min-w-0">
        <code lang="en" class={FLD_CODE}>{@render UI.camelWbr(fld.field)}</code>
        {#if rec.change_kind === "modified"}
          {@render UI.changeBadge(fld.kind, "px-1.5")}
        {/if}
        <span lang="en" class="ui-meta break-all">
          {chgKey && fld.kind === "modified"
            ? `#${fld.old_text_key} → #${fld.new_text_key}`
            : `#${hKey}`}
        </span>
      </div>
      {@render UI.historyBtn(() => openH(hKey))}
    </div>
    {#if fld.kind !== "modified"}
      <div class={fld.kind === "added" ? BOX_ADD : BOX_DEL}>
        {#if secLocale}
          {const showD = $derived(
            sec.diff.length > 0 && (viewMode === "diff" || (fld.kind === "removed" && sec.removed)),
          )}
          {@render twoCol(fld.text, secLocale, sec, showD)}
        {:else}
          <div lang={priLang} class="ui-prose">{fld.text}</div>
        {/if}
      </div>
    {:else}
      {const latest = $derived(recText(fld.diff, "new"))}
      {#if secLocale && (viewMode === "diff" || !sec.removed)}
        <BilingualText {...modBiP(fld, latest, sec)} />
      {:else if viewMode === "diff"}
        <DiffView blocks={fld.diff} text={latest} lang={priLang} />
      {:else if secLocale}
        {@render twoCol(latest, secLocale, sec, false)}
      {:else}
        <div lang={priLang} class="ui-prose">{latest}</div>
      {/if}
    {/if}
  </div>
{/snippet}
{#snippet diffCard(rec: T.ExcelDiffRecord, idx: number, openH: OpenH)}
  {const fields = $derived(rec.fields ?? [])}
  {const ctxFields = $derived(
    fields.filter((fl): fl is T.UnchangedExcelField => fl.kind === "unchanged"),
  )}
  {const chgFields = $derived(fields.filter((fl): fl is ChangedField => fl.kind !== "unchanged"))}
  <article class={cn("ui-card", idx >= 8 && "deferred-card")}>
    <div class="ui-card-hdr">
      <div class="ui-row min-w-0">
        {#if !isNewTable}{@render UI.changeBadge(rec.change_kind)}{/if}
        {@render EP.recordHeading(rec.record_id, p.diff?.id_field ?? "id", rangeStart + idx)}
      </div>
      {#if rec.new_line != null}
        <div class="ui-row-sm">
          <UI.AppLink href={buildFileHref("records", rec.new_line)} prefetch class={ACT_REC}>
            <Ic.LayoutList class="size-3.5" />{d.openRecord}
          </UI.AppLink>
          <UI.AppLink href={buildFileHref("json", rec.new_line)} prefetch class={ACT_MONO}>
            L{num(rec.new_line)} JSON<Ic.ArrowUpRight class="size-3" />
          </UI.AppLink>
        </div>
      {/if}
    </div>
    {#if ctxFields.length}
      <div class={CTX_STRIP}>
        <span class="ui-kicker">{d.contextStripLabel}</span>
        <div class="ui-stack-xs gap-1.5 md:gap-1">
          {#each ctxFields as ctx (`ctx-${idx}-${ctx.field}-${ctx.text_key}`)}
            {const sec = $derived(secOf(ctx))}
            <div
              class="flex flex-col gap-0.5 sm:flex-row sm:flex-wrap sm:items-baseline sm:gap-x-2"
            >
              <div class="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 sm:contents">
                <code lang="en" class="ui-meta-xs">{ctx.field}</code>
                <button {...ctxHBtn(ctx.text_key, openH)}>
                  <span lang="en">#{ctx.text_key}</span>
                </button>
              </div>
              <span
                lang={priLang}
                class="text-sm leading-relaxed break-words text-foreground/85 md:text-xs md:leading-normal md:font-medium md:text-foreground"
              >
                {ctx.text}
              </span>
              {#if secLocale && sec.text}
                <span class="hidden text-border sm:inline" aria-hidden="true">|</span>
                <span
                  lang={secLang}
                  class="border-l-2 border-border pl-2.5 text-sm leading-relaxed break-words text-foreground/80 sm:border-l-0 sm:pl-0 md:text-xs md:leading-normal md:text-muted-foreground"
                >
                  {sec.text.text}
                </span>
              {/if}
            </div>
          {/each}
        </div>
      </div>
    {/if}
    <div class="flex flex-col divide-y divide-border-subtle">
      {#each chgFields as fld, fIdx (`ch-${idx}-${fIdx}-${fld.field}`)}
        {@render fieldRow(rec, fld, openH)}
      {/each}
    </div>
  </article>
{/snippet}
{#snippet noChangesActions()}
  <div class="ui-row justify-center pt-1">
    {#if p.counterpart_diff}
      <UI.AppLink href={cpHref} {...PRI_A}>
        {cpText(p.counterpart_diff)}<Ic.ArrowRight class="size-3.5" />
      </UI.AppLink>
    {/if}
    <UI.AppLink href={buildFileHref("records")} prefetch data-variant="subtle" class={SUB_C}>
      <Ic.LayoutList class="size-3.5" />{d.browseRecordsCta}
    </UI.AppLink>
  </div>
{/snippet}
{#snippet filterPanel()}
  <div class="ui-panel gap-2.5 p-3 sm:gap-3 sm:p-3.5">
    <div class="flex flex-col gap-2.5 lg:flex-row lg:items-center lg:justify-between">
      <UI.FilterPillBar options={kOpts} value={qs.kind} onSelect={onKind} ariaLabel={cm.filters} />
      {@render EP.excelFilterForm(qIn, setQ, ph, subQ, hasF ? clear : null, true)}
    </div>
    {#if fieldSummaries.length}
      <div
        class={cn(
          toolsOpen ? "flex" : "hidden sm:flex",
          "flex-wrap items-center gap-1.5 border-t border-border-subtle pt-2.5 text-xs",
        )}
      >
        <span class="ui-kicker">{d.fieldsLabel}</span>
        {#each [null, ...fieldSummaries] as fs (fs?.field ?? "__all__")}
          <button {...fcA(fs, qs.field === (fs?.field ?? null))}>
            {#if fs}
              <span lang="en">{fs.field}</span>{@render EP.diffCountRow(
                fs,
                "text-[11px]",
                false,
                true,
              )}
            {:else}
              {d.allFields}
            {/if}
          </button>
        {/each}
      </div>
    {/if}
    {#if records.length || fieldSummaries.length}
      <div class="ui-between border-t border-border-subtle pt-2 text-xs text-muted-foreground">
        {#if records.length}<span>{resText}</span>{/if}
        <button
          type="button"
          aria-expanded={toolsOpen}
          onclick={() => (toolsOpen = !toolsOpen)}
          data-size="sm"
          data-variant={toolsOpen || qs.field !== null ? "accent" : "subtle"}
          class="ui-btn ml-auto shrink-0 sm:hidden"
        >
          <Ic.SlidersHorizontal class="size-3.5" />{cm.filters}{#if qs.field !== null}
            <span class="ui-badge" data-size="xs" data-tone="primary">1</span>
          {/if}
        </button>
        {#if records.length}
          <div
            class={cn(
              toolsOpen ? "flex w-full justify-end pt-1 sm:w-auto sm:pt-0" : "hidden sm:flex",
            )}
          >
            {@render pageSizeToggle([25, 50, 100], qs.limit, (l) => go({ limit: l, page: 1 }))}
          </div>
        {/if}
      </div>
    {/if}
  </div>
{/snippet}
{#snippet diffBody(openH: OpenH)}
  <div class="ui-stack">
    <div class="ui-between">
      <p class="text-sm text-muted-foreground">
        {win ? UI.paren(d.subtitleNoWindow, win) : d.subtitleNoWindow}
      </p>
      {#if hasAnyMod}{@render UI.diffToggle(viewMode, (v) => (viewMode = v))}{/if}
    </div>
    {#if p.error !== null}{@render UI.errorAlert(p.error)}{/if}
    {#if !p.diff}
      {@render UI.emptyState({
        title: noChgTitle,
        message: d.emptyNoChangesBody,
        children: noChangesActions,
      })}
    {:else}
      {const out = $derived(!records.length && totalRecords > 0 && qs.page > 1)}
      {@render filterPanel()}
      {#if !records.length}
        {@render UI.emptyState(emptyCfg(out))}
      {:else}
        <div class="flex flex-col gap-3">
          {#each
            records as rec, idx (`diff-rec-${idx}-${rec.record_id ?? "none"}-${rec.new_line ?? "none"}`)
          }
            {@render diffCard(rec, idx, openH)}
          {/each}
        </div>
      {/if}
      {#if totalRecords > qs.limit}
        <PaginationBar page={qs.page} total={totalRecords} limit={qs.limit} {buildPageUrl} />
      {/if}
    {/if}
  </div>
{/snippet}

<ExcelPageLayout
  {...epM}
  diffCounts={p.diff?.counts ?? null}
  diffToVersion={p.diff?.to_version ?? null}
  {secondaryLoading}
  {...epH}
  children={diffBody}
/>
