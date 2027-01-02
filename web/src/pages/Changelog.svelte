<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import { onDestroy } from "svelte";

  import AppShell from "@/components/AppShell.svelte";
  import DialogueChangelogView from "@/components/dialogue/DialogueChangelogView.svelte";
  import * as EP from "@/components/excel/ExcelPageLayout.svelte";
  import TextSearchWorkspace from "@/components/search/TextSearchWorkspace.svelte";
  import * as UI from "@/components/shared";
  import * as Ic from "@/components/shared/icons.ts";
  import type * as T from "@/generated/types";
  import { buildDialogueChangelogUrl } from "@/lib/dialogue-url.ts";
  import { matchesExcelFilenameQuery as matchFn } from "@/lib/excel-format.ts";
  import * as exUrl from "@/lib/excel-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import * as su from "@/lib/search-url.ts";
  import { ChunkedListController, DebouncedValue } from "@/lib/ui.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  type ExSort = "total" | "modified" | "alpha";
  type ExKind = T.ExcelChangelogEntry["change_kind"];
  type ExEntry = T.ExcelChangelogEntry;
  const EX_SORTS: readonly ExSort[] = ["total", "modified", "alpha"];
  const EX_GRID =
    "md:grid md:grid-cols-[minmax(0,1fr)_5.75rem_6.25rem_5.75rem_11rem] md:items-center";
  const EX_HDR = `hidden border-b border-border bg-surface-subtle text-xs font-medium text-muted-foreground ${EX_GRID}`;
  const EX_ROW = `flex flex-col gap-2 px-3.5 py-3 transition-colors hover:bg-surface-subtle/70 md:gap-0 md:p-0 ${EX_GRID}`;
  const EX_TONES = [
    "border-diff-add-border/60 bg-diff-add/50",
    "border-diff-mod-border/60 bg-diff-mod/50",
    "border-diff-del-border/60 bg-diff-del/50",
  ] as const;
  const NAME_LNK =
    "group min-w-0 font-mono text-sm font-medium break-words focus-visible:rounded-sm";
  const ACT_C = "archival-action justify-center hover:bg-card";
  const ACT_SEC = "border-border-subtle text-muted-foreground";
  const TAB_CNT =
    "rounded-full bg-surface-subtle px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground sm:px-2 sm:text-xs";
  const TAB_DIS =
    "rounded-full border border-disabled-pill-border bg-disabled-pill px-1.5 py-0.5 text-[11px] font-medium text-disabled-pill-foreground sm:px-2 sm:text-xs";
  const TAB_A = {
    prefetch: true,
    class: "ui-tab gap-1.5 px-2 py-1.5 text-[0.8125rem] sm:gap-2 sm:px-3 sm:py-2 sm:text-sm",
  } as const;
  const exTot = (e: ExEntry) => e.added_records + e.modified_records + e.removed_records;
  const byName = (a: ExEntry, b: ExEntry) => a.filename.localeCompare(b.filename);

  const { fmt, num } = i18n;
  let p: T.ChangelogPageProps = $props();
  const { bundle, versions, response, error, active_tab: tab } = $derived(p);
  const s = $derived(p.state);
  const ps = $derived(p.patch_summary);
  const cl = $derived(i18n.t.changelog);
  const cm = $derived(i18n.t.common);
  const ec = $derived(i18n.t.excel.changelog);
  const loc = $derived<su.Locale>(
    (tab === "text" ? s : tab === "excel" ? p.excel_state : p.dialogue_state)?.locale ??
      (i18n.lang === "zh-Hans" ? "CHS" : "EN"),
  );
  const pick = <V>(en: V, chs: V): V => (loc === "EN" ? en : chs);
  const navCl = (path: string, ch: su.Channel) =>
    su.buildChannelNavUrl(path, ch, loc, { allowBetaDialogue: bundle.has_beta_dialogue });
  const fromVer = $derived(ps[`${tab}_from_version`] ?? ps.from_version);
  const tabs = $derived.by(() => {
    const [ch, nv] = [s.channel, i18n.t.nav];
    const hasD = su.channelHasDialogue(bundle, ch);
    const dCh: su.Channel = hasD ? ch : ch === "REL" && bundle.has_beta_dialogue ? "BETA" : "REL";
    const tSt =
      tab === "text"
        ? s
        : su.createDefaultSearchState({ channel: ch, locale: loc, changelog: "all" });
    const tUrl = su.buildTextSearchUrl(tSt, { changelogMode: true, hasChannelDialogue: hasD });
    const exN = pick(
      ps.excel_added_en + ps.excel_modified_en,
      ps.excel_added_chs + ps.excel_modified_chs,
    );
    const txN = pick(
      ps.text_added_en + ps.text_modified_en,
      ps.text_added_chs + ps.text_modified_chs,
    );
    const dlN =
      pick(ps.dialogue_collections_en, ps.dialogue_collections_chs) ?? ps.dialogue_collections;
    return [
      ["excel", nv.excel, Ic.Table2, navCl("/changelog/excel", ch), exN],
      ["text", nv.text, Ic.Search, tUrl, txN],
      ["dialogue", nv.dialogue, Ic.MessagesSquare, navCl("/changelog/dialogue", dCh), dlN],
    ] as const;
  });
  const pageTitle = $derived.by(() => {
    const site = i18n.t.siteName;
    if (tab === "excel") return `${cl.excelPreviewTitle} — ${site}`;
    if (tab === "dialogue") return `${cm.dialogueChangelog} — ${site}`;
    const qPfx = s.mode === "fuzzy" && s.q.trim() ? `${s.q.trim().slice(0, 48)} — ` : "";
    return `${qPfx}${cl.heading} — ${site}`;
  });
  const switchCh = (next: su.Channel) => {
    if (tab === "excel") return void router.get(navCl("/changelog/excel", next));
    if (tab === "text") {
      const nextSt = su.switchTextSearchChannel(s, next, { versions, bundle });
      return void router.get(
        su.buildTextSearchUrl(nextSt, {
          changelogMode: true,
          hasChannelDialogue: su.channelHasDialogue(bundle, next),
        }),
      );
    }
    const ds = p.dialogue_state;
    const view = next === "REL" && ds?.view === "redacted_voice" ? "collections" : ds?.view;
    router.get(
      ds
        ? buildDialogueChangelogUrl({ ...ds, channel: next, view })
        : navCl("/changelog/dialogue", next),
    );
  };

  let exQ = $state("");
  const exDebouncedQ = new DebouncedValue("", 135);
  const exChunked = new ChunkedListController(80, 80);
  onDestroy(() => (exDebouncedQ.dispose(), exChunked.dispose()));
  let exKind = $derived.by<"all" | ExKind>(
    () => (void p.excel_state?.channel, void p.excel_state?.locale, "all"),
  );
  let sort = $state<ExSort>("total");
  const exEntries = $derived(p.excel_changelog?.entries ?? []);
  const exSum = $derived(p.excel_changelog?.summary);
  const [exAddN, exModN] = $derived([exSum?.added_files ?? 0, exSum?.modified_files ?? 0]);
  const effK = $derived<"all" | ExKind>(
    (exKind === "added" && !exAddN) || (exKind === "modified" && !exModN) ? "all" : exKind,
  );
  const exFiltered = $derived.by(() => {
    const q = exDebouncedQ.value.trim();
    const ok = (e: ExEntry) =>
      (effK === "all" || e.change_kind === effK) && (!q || matchFn(e.filename, q));
    const cmp = (a: ExEntry, b: ExEntry) =>
      sort === "alpha"
        ? byName(a, b)
        : (sort === "modified" ? b.modified_records - a.modified_records : 0) ||
          exTot(b) - exTot(a) ||
          byName(a, b);
    return exEntries.filter(ok).toSorted(cmp);
  });
  const exResetKey = $derived(
    `${p.excel_state?.channel ?? ""}:${p.excel_state?.locale ?? ""}|${effK}|${exDebouncedQ.value.trim()}|${sort}`,
  );
  const attachExChunked = exChunked.attach(
    () => exFiltered.length,
    () => exResetKey,
  );
  const exSections = $derived(
    (
      [
        ["added", ec.sectionNew, Ic.Sparkles, "text-diff-add-foreground"],
        ["modified", ec.sectionModified, Ic.FileDiff, "text-diff-mod-foreground"],
      ] as const
    ).flatMap(([k, lbl, Icon, tone]) => {
      const rows = exFiltered.filter((e) => e.change_kind === k);
      return rows.length ? ([[`excel-cl-${k}-heading`, lbl, rows, Icon, tone]] as const) : [];
    }),
  );
  const exVisibleSections = $derived.by(() => {
    let rem = exChunked.limit;
    const out: Array<
      readonly [string, string, readonly ExEntry[], number, typeof Ic.Sparkles, string]
    > = [];
    for (const [id, lbl, rows, Icon, tone] of exSections) {
      if (rem <= 0) break;
      const shown = rows.length <= rem ? rows : rows.slice(0, rem);
      out.push([id, lbl, shown, rows.length, Icon, tone]);
      rem -= shown.length;
    }
    return out;
  });
  const exKpis = $derived<readonly (readonly [string, string, string, string?])[]>([
    [
      ec.kpis[0]!,
      num(exAddN + exModN),
      "text-foreground",
      fmt(cm.addedModSummary, { added: num(exAddN), modified: num(exModN) }),
    ],
    [ec.kpis[1]!, `+${num(exSum?.added_records ?? 0)}`, "text-diff-add-foreground"],
    [ec.kpis[2]!, `~${num(exSum?.modified_records ?? 0)}`, "text-diff-mod-foreground"],
    [ec.kpis[3]!, `-${num(exSum?.removed_records ?? 0)}`, "text-diff-del-foreground"],
  ]);
  const kp = (value: ExKind, l: string, n: number, tone: "add" | "mod") =>
    n ? [{ value, label: UI.parenCount(l, n), tone }] : [];
  const kOpts = $derived<readonly UI.FilterPillOption<"all" | ExKind>[]>([
    { value: "all", label: UI.parenCount(i18n.t.dialogue.families.all, exAddN + exModN) },
    ...kp("added", ec.sectionNew, exAddN, "add"),
    ...kp("modified", ec.sectionModified, exModN, "mod"),
  ]);
  const setExLoc = (locale: su.Locale) =>
    p.excel_state &&
    locale !== p.excel_state.locale &&
    router.get(exUrl.buildExcelChangelogUrl({ channel: p.excel_state.channel, locale }));
  const exPh = $derived(ec.filterPlaceholder);
  const sOpts = $derived(EX_SORTS.map((v) => ({ value: v, label: ec.sortOptions[v] })));
  const setK = (v: "all" | ExKind) => (exKind = v);
  const setS = (v: string) => (sort = v as ExSort);
  const onExQInput = (e: Event & { currentTarget: HTMLInputElement }) => {
    exQ = e.currentTarget.value;
    exDebouncedQ.set(exQ);
  };
  const onExQClear = () => {
    exQ = "";
    exDebouncedQ.flush("");
  };
  const clearEx = () => ((exQ = ""), exDebouncedQ.flush(""), (exKind = "all"));
  const actA = (href: string, full: string, pri: boolean) => ({
    prefetch: true,
    href,
    "aria-label": full,
    title: full,
    class: cn(ACT_C, pri ? "bg-surface-subtle" : ACT_SEC),
  });
  const curA = (a: boolean) => ({
    "aria-current": a ? ("page" as const) : undefined,
    "data-active": a ? "" : undefined,
  });
  const shA = $derived({ bundle, channel: s.channel, locale: loc, onChannelSwitch: switchCh });
  const sortO = $derived({ value: sort, options: sOpts, ariaLabel: cm.sortLabel, onchange: setS });
  const VER_B = "ui-badge px-2.5";
  const verC = $derived(
    cn(VER_B, i18n.lang === "en" && "font-mono", ps.channel !== "BETA" && "border-border"),
  );
  const tsw1 = $derived({ bundle, versions, state: s, response, error, changelogMode: true });
  const tsw2 = $derived({
    activeContainerLabel: p.active_container_label,
    maxExactTerms: p.max_exact_terms,
    maxQueryChars: p.max_query_chars,
  });
  const tsw3 = $derived({
    maxSearchOffset: p.max_search_offset,
    maxDocKeysOffset: p.max_doc_keys_offset,
  });
  const allTextHref = $derived(
    su.buildTextSearchUrl(
      {
        ...s,
        scope: "latest",
        as_of_version: null,
        last_seen_min: null,
        last_seen_max: null,
        changelog: null,
        page: 1,
      },
      {
        changelogMode: false,
        hasChannelDialogue: su.channelHasDialogue(bundle, s.channel),
      },
    ),
  );
  const ALL_TEXT_BTN =
    "ui-btn border-border hover:border-primary/50 hover:bg-accent hover:text-accent-foreground";
  const rowActs = (fn: string, o: { channel: su.Channel; locale: su.Locale }) =>
    [
      [exUrl.buildExcelDiffUrl(fn, o), cm.diff, Ic.FileDiff, true],
      [exUrl.buildExcelFileUrl(fn, o), cm.browse, Ic.Table2, false],
    ] as const;
  const exEmpty1 = $derived({
    message: cm.emptyFiltered,
    actionLabel: cm.clearFilters,
    onAction: clearEx,
  });
  const fallbackEmpty = $derived.by(() => {
    const ex = tab === "excel";
    const msg = ex
      ? fmt(ec.emptyNoEntries, { locale: loc })
      : fmt(cl.dialogueUnavailableNote, { channel: i18n.t.channels[s.channel] });
    return {
      title: ex ? cl.excelPreviewTitle : cm.dialogueChangelog,
      message: msg,
      Icon: ex ? Ic.Table2 : Ic.MessagesSquare,
    };
  });
</script>

{#snippet exBar(esLoc: su.Locale)}
  <div class="ui-panel gap-2.5 lg:flex-row lg:items-center lg:justify-between">
    <search class="min-w-0 flex-1">
      <UI.SearchInput
        value={exQ}
        oninput={onExQInput}
        onclear={onExQClear}
        ariaLabel={exPh}
        placeholder={exPh}
        class="w-full"
      />
    </search>
    <div class="ui-row">
      <UI.FilterPillBar options={kOpts} value={effK} onSelect={setK} ariaLabel={cm.filters} />
      {@render UI.selectField(sortO)}
      {@render UI.localeSwitcher(esLoc, setExLoc, p.supported_locales)}
    </div>
  </div>
{/snippet}
{#snippet exRow(entry: ExEntry, idx: number, opts: { channel: su.Channel; locale: su.Locale })}
  {const acts = $derived(rowActs(entry.filename, opts))}
  <li class={cn(EX_ROW, idx >= 16 && "deferred-excel-row")}>
    <div class="min-w-0 md:px-4 md:py-2.5">
      <UI.AppLink href={acts[0][0]} prefetch class={NAME_LNK}>
        {@render EP.splitName(entry.filename, true)}
      </UI.AppLink>
    </div>
    <div class="flex flex-wrap items-center justify-between gap-2 md:contents">
      <div class="flex flex-wrap items-center gap-1.5 md:contents">
        {#each
          EP.diffCounts(entry.added_records, entry.modified_records, entry.removed_records) as [
            pfx,
            n,
            cTone,
          ], ci (pfx)
        }
          <div
            class={cn(
              "font-mono text-xs whitespace-nowrap tabular-nums md:block md:px-3 md:py-2.5 md:text-right",
              n === 0 && "hidden md:block",
            )}
          >
            {#if n > 0}
              <span
                class={cn(
                  "inline-flex items-center rounded-md border px-1.5 py-0.5 text-xs font-medium md:border-0 md:bg-transparent md:p-0",
                  EX_TONES[ci],
                  cTone,
                )}
              >
                {pfx}{num(n)}
              </span>
            {:else}
              <span class="text-muted-foreground">0</span>
            {/if}
          </div>
        {/each}
      </div>
      <div
        class="ml-auto inline-flex items-center justify-end gap-1.5 text-xs md:ml-0 md:py-2.5 md:pr-4 md:pl-2 md:whitespace-nowrap"
      >
        {#each acts as [href, lbl, ActIcon, pri] (lbl)}
          <UI.AppLink {...actA(href, `${lbl} — ${entry.filename}`, pri)}>
            <ActIcon class="size-3.5 shrink-0" /><span>{lbl}</span>
          </UI.AppLink>
        {/each}
      </div>
    </div>
  </li>
{/snippet}
{#snippet excelChangelog(es: T.ExcelChangelogQueryState)}
  {const opts = $derived({ channel: es.channel, locale: es.locale })}
  {#snippet emptyLocale()}
    {@render UI.localeSwitcher(es.locale, setExLoc, p.supported_locales)}
  {/snippet}
  <div {@attach attachExChunked} class="ui-stack">
    <div class="grid grid-cols-2 gap-3 sm:grid-cols-4">
      {#each exKpis as [label, value, tone, sub] (label)}
        <div class="ui-panel gap-1">
          <span class="ui-kicker">{label}</span>
          <span class={cn("font-mono text-xl font-semibold tabular-nums", tone)}>{value}</span>
          {#if sub}<span class="ui-meta-xs">{sub}</span>{/if}
        </div>
      {/each}
    </div>
    {#if !exEntries.length}
      {@render UI.emptyState({
        message: fmt(ec.emptyNoEntries, { locale: es.locale }),
        children: emptyLocale,
      })}
    {:else}
      {@render exBar(es.locale)}
      {#if !exFiltered.length}
        {@render UI.emptyState(exEmpty1)}
      {:else}
        <div class="flex flex-col gap-5">
          {#each exVisibleSections as [id, label, rows, totalRows, Icon, tone] (id)}
            <section class="flex flex-col gap-3">
              <div class="flex items-center gap-2">
                <Icon class={cn("size-4", tone)} />
                <h2 {id} class="ui-h2 text-foreground">{label}</h2>
                <span class="ui-badge font-mono" data-tone="sec" data-size="md">
                  {num(totalRows)}
                </span>
              </div>
              <div role="region" aria-labelledby={id} class="archival-card">
                <div class={EX_HDR}>
                  <div class="px-4 py-2.5 whitespace-nowrap">{cm.table}</div>
                  {#each [`+${cm.added}`, `~${cm.modified}`, `-${cm.removed}`] as col (col)}
                    <div class="px-3 py-2.5 text-right font-mono whitespace-nowrap">{col}</div>
                  {/each}
                  <div class="py-2.5 pr-4 pl-2 text-right whitespace-nowrap">{cm.actions}</div>
                </div>
                <ul class="divide-y divide-border-subtle">
                  {#each rows as entry, idx (entry.filename)}
                    {@render exRow(entry, idx, opts)}
                  {/each}
                </ul>
              </div>
            </section>
          {/each}
        </div>
      {/if}
    {/if}
  </div>
{/snippet}

<svelte:head>
  <title>{pageTitle}</title>
</svelte:head>
<AppShell {...shA} activeNav="changelog" requiresDialogue={tab === "dialogue"}>
  <div class="ui-stack">
    <div class="flex flex-col gap-3 border-b border-border">
      <div class="ui-between min-h-8.5">
        <h1 class="ui-h1">{cl.heading}</h1>
        <div class="ui-row-sm">
          {#if fromVer && ps.to_version}
            <span data-tone={ps.channel === "BETA" ? "beta" : "sec"} data-size="md" class={verC}>
              {`${i18n.t.channels[ps.channel]} ${fromVer} → ${ps.to_version}`}
            </span>
          {/if}
          {#if tab === "text"}
            <UI.AppLink href={allTextHref} prefetch data-variant="subtle" class={ALL_TEXT_BTN}>
              <Ic.Search class="size-3.5" />{i18n.t.search.searchInAllText}
            </UI.AppLink>
          {/if}
        </div>
      </div>
      <nav {@attach UI.tabBarScroll} aria-label={cm.viewsAria} class="ui-tab-bar border-b-0">
        {#each tabs as [id, label, Icon, href, count] (id)}
          <UI.AppLink {...TAB_A} {href} {...curA(tab === id)}>
            <Icon class="hidden size-4 sm:inline-block" />{label}
            {#if count !== null}
              <span class={TAB_CNT}>{num(count)}</span>
            {:else}
              <span class={TAB_DIS}>{cl.dialogueTabUnavailable}</span>
            {/if}
          </UI.AppLink>
        {/each}
      </nav>
    </div>
    {#if tab === "text"}
      <TextSearchWorkspace {...tsw1} {...tsw2} {...tsw3} />
    {:else if tab === "excel" && p.excel_state && p.excel_changelog}
      {@render excelChangelog(p.excel_state)}
    {:else if tab === "dialogue" && p.dialogue_state && p.dialogue_tab_counts}
      <DialogueChangelogView
        shortSha={bundle.short_sha}
        supportedLocales={p.supported_locales}
        state={p.dialogue_state}
        tabCounts={p.dialogue_tab_counts}
        changelog={p.dialogue_changelog ?? null}
        addedSpeakers={p.dialogue_added_speakers ?? null}
        redactedVoiceCues={p.dialogue_redacted_voice_cues ?? null}
        hasRedactedVoiceCues={Boolean(p.dialogue_has_redacted_voice_cues)}
        questTags={p.dialogue_quest_tags ?? []}
      />
    {:else}
      {#snippet emptyIcon()}
        <fallbackEmpty.Icon class="order-first size-5 text-muted-foreground" />
      {/snippet}
      {@render UI.emptyState({
        title: fallbackEmpty.title,
        message: fallbackEmpty.message,
        children: emptyIcon,
      })}
    {/if}
  </div>
</AppShell>
