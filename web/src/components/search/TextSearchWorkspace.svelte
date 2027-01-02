<script lang="ts" module>
  import { MediaQuery } from "svelte/reactivity";

  import type { Channel } from "@/lib/search-url.ts";

  const isSm = new MediaQuery("(min-width: 40rem)", false);

  export const isItemLiveInChannel = (
    item: { readonly in_latest_rel: boolean; readonly in_latest_beta: boolean },
    channel: Channel,
  ): boolean => (channel === "BETA" ? item.in_latest_beta : item.in_latest_rel);
</script>

<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import CircleQuestionMark from "@lucide/svelte/icons/circle-question-mark";
  import Plus from "@lucide/svelte/icons/plus";
  import RotateCcw from "@lucide/svelte/icons/rotate-ccw";
  import SearchX from "@lucide/svelte/icons/search-x";
  import Trash from "@lucide/svelte/icons/trash";
  import { onDestroy, untrack } from "svelte";
  import type { Attachment } from "svelte/attachments";
  import { SvelteSet } from "svelte/reactivity";

  import AnnotatedText from "@/components/search/AnnotatedText.svelte";
  import AutocompleteInput from "@/components/search/AutocompleteInput.svelte";
  import BilingualText, * as BT from "@/components/search/BilingualText.svelte";
  import DiffView from "@/components/search/DiffView.svelte";
  import PaginationBar, { pageSizeToggle } from "@/components/search/PaginationBar.svelte";
  import * as UI from "@/components/shared";
  import { isImeKey } from "@/components/shared/combobox.svelte.ts";
  import * as Ic from "@/components/shared/icons.ts";
  import type * as T from "@/generated/types";
  import * as DF from "@/lib/dialogue-filter.ts";
  import { buildSpeakerTooltip } from "@/lib/dialogue-script.ts";
  import * as DU from "@/lib/dialogue-url.ts";
  import { computeDocKeysWindow, DOC_KEYS_DEFER_AFTER_INDEX } from "@/lib/doc-keys.ts";
  import * as EQ from "@/lib/exact-query.ts";
  import { buildExcelRefUrl } from "@/lib/excel-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import * as S from "@/lib/search-url.ts";
  import { formatLaggingTextSource, laggingTextSources } from "@/lib/sources.ts";
  import {
    collectSharedSecondary,
    formatDialogueSpeaker,
    shouldShowKeyVersionSpan,
  } from "@/lib/text-render.ts";
  import { ClipboardCopy } from "@/lib/ui.svelte.ts";
  import { cn } from "@/lib/utils.ts";

  type Hit = T.SearchHit;
  type HKey = T.HydratedKey;
  type StrSet = ReadonlySet<string>;
  type Alt = T.SecondaryText;
  type Dm = UI.DiffViewMode;
  type InEv = Event & { currentTarget: HTMLInputElement };
  type Chip = readonly [string, string, string, Partial<T.TextSearchQueryState>, string?];
  type RefChip = ReturnType<typeof buildRefChips>[number];
  type VoidFn = () => void;
  type KeyHistoryComp = typeof import("@/components/search/KeyHistoryDrawer.svelte").default;
  interface MutableExactGroup {
    id: string;
    terms: string[];
  }
  interface MutableExactDraft {
    outerOp: EQ.ExactOuterOp;
    groups: MutableExactGroup[];
    exclude: string[];
    unsupportedCustomExpr: EQ.ExactExpr | null;
  }
  type LoadedKeys = {
    key: string;
    extra: readonly HKey[];
    total: number | null;
    exhausted: boolean;
    status: "idle" | "loading" | "error";
  };

  const toMutableDraft = (st: EQ.ExactBuilderState): MutableExactDraft => ({
    outerOp: st.outerOp,
    groups: st.groups.map((g) => ({ id: g.id, terms: [...g.terms] })),
    exclude: [...st.exclude],
    unsupportedCustomExpr: st.unsupportedCustomExpr,
  });

  const TEXT_SOURCES: readonly S.TextSource[] = ["TextMap", "Readable", "Subtitle"];
  const REF_KINDS: readonly S.RefKind[] = ["dialogue", "excel", "none"];
  const CHANGELOG_OPTS: readonly S.ChangelogFilter[] = ["all", "added", "modified"];
  const BASE_SORTS = "newest oldest alpha_asc alpha_desc length_asc length_desc".split(
    " ",
  ) as readonly S.SearchSort[];
  const PREFIXED = new Set(["homeworld", "gcg", "role_combat"]);
  const BTN = { type: "button" } as const;
  const GHOST_B = { ...BTN, "data-variant": "ghost" } as const;
  const NO_SPK = { speaker_name: null, talk_role_id: null };
  const NO_CON = { collection_id: null, chapter_id: null, activity_id: null };
  const NO_VER = { first_seen_kind: "value" as const, first_seen_min: null, first_seen_max: null };
  const NO_LS = { last_seen_min: null, last_seen_max: null };
  const NO_ARR = { text_sources: [], ref_kinds: [], excel_filename: null };
  const NO_LIVE_REFS: Partial<T.TextSearchQueryState> = {
    ...NO_SPK,
    ...NO_CON,
    ref_kinds: [],
    excel_filename: null,
  };
  const CLEAR: Partial<T.TextSearchQueryState> = {
    ...NO_SPK,
    ...NO_CON,
    ...NO_VER,
    ...NO_LS,
    ...NO_ARR,
  };
  const EM_ICO = "order-first size-6 text-muted-foreground";
  const HELP_POP =
    "search-help-popover w-[calc(100vw-2rem)] max-w-[calc(100vw-2rem)] rounded-xl border border-border bg-popover p-3.5 text-xs text-popover-foreground shadow-lg sm:w-88";
  const HELP_TRIG = "ui-btn border-border text-muted-foreground hover:text-foreground";
  const HELP_UL =
    "mt-2.5 flex list-disc flex-col gap-1.5 pl-4 leading-relaxed text-muted-foreground";
  const HIDE_A = {
    ...GHOST_B,
    popovertargetaction: "hide",
    class: "ui-icon-btn rounded-sm",
  } as const;
  const CHIP_LINK =
    "group ui-chip max-w-full flex-nowrap items-start gap-1.5 rounded-md bg-card px-2 py-1 text-xs leading-snug text-muted-foreground hover:border-primary/50 hover:bg-accent/40 hover:text-foreground sm:py-0.5";
  const CHIP_MORE =
    "ui-chip rounded-md bg-card px-2 py-1 text-xs font-medium text-primary hover:bg-accent hover:text-accent-foreground sm:py-0.5";
  const CHIP_RM =
    "ui-pill h-auto gap-1 py-0.5 hover:border-primary/50 hover:bg-accent hover:text-accent-foreground";
  const CHIP_CNT = "shrink-0 rounded-sm bg-surface-subtle px-1 py-px font-mono text-[10px]";
  const CHIP_TTL = "rounded-sm bg-surface-subtle px-1.5 py-px text-[11px] break-words";
  const ALT_BOX =
    "flex flex-col gap-1.5 rounded-md border border-border-subtle bg-card px-2.5 py-1.5 text-xs leading-relaxed";
  const ALT_LBL =
    "mr-1.5 inline-flex items-center gap-1.5 font-mono font-medium text-muted-foreground";
  const ARR_ICO =
    "mt-0.5 size-3 shrink-0 text-muted-foreground/70 transition-colors group-hover:text-primary";
  const TERM_IN = "ui-input w-full min-w-0 flex-1 rounded-md sm:w-52 sm:flex-none";
  const EX_B =
    "inline-flex shrink-0 items-center rounded-sm px-2 py-0.5 font-mono text-xs font-semibold";
  const NOT_B = `${EX_B} border border-diff-del-border bg-diff-del text-diff-del-foreground`;
  const MAT_B = `${EX_B} bg-accent text-accent-foreground`;
  const DEL_C = "size-8 hover:bg-destructive/10 hover:text-destructive sm:size-7";
  const RM_TERM_C = "size-8 sm:size-7";
  const CS_IN =
    "size-3.5 rounded-xs border border-input accent-primary disabled:cursor-not-allowed";
  const CS_LBL = "inline-flex items-center gap-1.5 select-none";
  const CS_DIS = `${CS_LBL} cursor-not-allowed text-muted-foreground`;
  const CS_EN = `${CS_LBL} cursor-pointer text-foreground`;
  const PAGE_BTN = "ui-btn h-auto min-h-10 rounded-md px-3.5 sm:min-h-8";
  const PAGE_LAST = `${PAGE_BTN} font-semibold`;
  const BROWSE_B = "ui-btn";
  const MORE_BTN = "ui-btn h-auto min-h-9 w-full sm:w-auto";
  const TTL_PRI = "min-w-0 text-sm font-semibold break-words text-foreground sm:truncate";
  const TTL_SEC = "min-w-0 text-sm break-words text-muted-foreground sm:truncate";
  const KEY_C = "font-mono text-xs font-semibold break-all text-foreground";
  const DRW_TTL = "truncate text-xs font-semibold text-foreground";
  const PLUS_M = "ui-btn font-mono";
  const PLUS_D = "ui-btn px-2.5";
  const PRI_CP = { size: "md", variant: "subtle", class: undefined } as const;
  const DRW_PREV = "line-clamp-1 text-xs leading-relaxed text-muted-foreground sm:line-clamp-2";
  const SPK_WRAP = "inline-flex min-w-0 flex-wrap items-center gap-x-1 gap-y-0.5";
  const EX_LBL = "min-w-0 font-mono font-medium break-words text-foreground";
  const SCOPE_ITEM =
    "inline-flex h-auto min-h-7 flex-1 items-center justify-center gap-1 rounded-md px-2.5 py-1 text-center text-[0.8125rem] leading-tight whitespace-nowrap transition-colors sm:flex-none md:text-xs";
  const SCOPE_ON = "bg-primary font-semibold text-primary-foreground";
  const SCOPE_OFF = "text-muted-foreground hover:bg-muted hover:text-foreground";
  const SCOPE_SEL_WRAP = `${SCOPE_ITEM} ${SCOPE_ON} relative has-[select:focus-visible]:ring-2 has-[select:focus-visible]:ring-ring has-[select:focus-visible]:ring-offset-1`;
  const V_BASE = { mono: true, class: "min-w-0 flex-1" } as const;
  const toOpts = <V extends string>(vs: readonly V[], lbls: Record<V, string>) =>
    vs.map((value) => ({ value, label: lbls[value] }));
  const hitUid = (h: Hit) =>
    `${h.doc_id}:${h.change?.kind === "modified" ? h.change.old_doc_id : "0"}`;
  const hasMod = (c?: { kind: string; diff?: readonly unknown[] } | null) =>
    c?.kind === "modified" && (c.diff?.length ?? 0) > 0;
  function toggleOrd<V extends string>(c: readonly V[], o: readonly V[], v: V, one = false) {
    if (c.includes(v)) return one ? [] : c.filter((x) => x !== v);
    return one ? [v] : o.filter((x) => x === v || c.includes(x));
  }
  function formatContainer(ref: T.DialogueLineRef): string {
    if (DF.isPoolCollectionKind(ref.collection_kind))
      return DU.getPoolLabel(ref.collection_id, i18n.t);
    const title = ref.collection_title?.trim() ?? "";
    if (PREFIXED.has(ref.collection_kind))
      return `${DU.getCollectionKindLabel(ref.collection_kind, i18n.t)} · ${title || ref.collection_id}`;
    const ch = [ref.chapter_num?.trim(), ref.chapter_title?.trim()].filter(Boolean).join(" ");
    return ch && title && title !== ch && title !== (ref.chapter_title?.trim() ?? "")
      ? `${title} · ${ch}`
      : ch || title || ref.activity_title || ref.collection_id;
  }

  let p: {
    bundle: T.BundleInfo;
    versions: readonly T.VersionOption[];
    state: T.TextSearchQueryState;
    response: T.SearchResponse | null;
    error: string | null;
    activeContainerLabel: string | null;
    maxExactTerms: number;
    maxQueryChars: number;
    maxSearchOffset: number | null;
    maxDocKeysOffset: number | null;
    changelogMode: boolean;
  } = $props();
  const { fmt, num } = i18n;
  const uid = $props.id();
  const helpId = `search-help-${uid}`;
  const cb = new ClipboardCopy();
  let helpOpen = $state(false);
  let trayOpen = $state(false);
  let helpTriggerEl: HTMLButtonElement | null = null;
  let helpPopoverEl: HTMLDivElement | null = null;
  let composing = false;
  let keysAc: AbortController | null = null;
  let destroyed = false;
  let modeReqSeq = 0;
  let secReqSeq = 0;
  let KeyHistoryDrawerComp = $state.raw<KeyHistoryComp | null>(null);
  let historyDrawerPromise: Promise<KeyHistoryComp> | null = null;
  const loadHistoryDrawer = () => {
    if (KeyHistoryDrawerComp || historyDrawerPromise) return;
    historyDrawerPromise = import("@/components/search/KeyHistoryDrawer.svelte")
      .then((m) => {
        KeyHistoryDrawerComp = m.default;
        return m.default;
      })
      .catch((err) => {
        historyDrawerPromise = null;
        throw err;
      });
  };
  const abortKeys = () => (keysAc?.abort(), (keysAc = null));
  onDestroy(() => ((destroyed = true), cb.dispose(), abortKeys()));

  const { state: qs, bundle, versions, response, error, changelogMode: isCl } = $derived(p);
  const [cm, s] = $derived([i18n.t.common, i18n.t.search]);
  const [r, f, ex, kd] = $derived([s.results, s.filters, s.exact, s.keysDrawer]);
  const serverExactKey = $derived(qs.exact ? JSON.stringify(qs.exact) : "");
  let qDraft = $derived(qs.q);
  let opDraft = $derived<T.TextSearchQueryState["operator"]>(qs.operator);
  let keyDraft = $derived(qs.key);
  let exactDraft = $derived.by<MutableExactDraft>(() => {
    void serverExactKey;
    const draft = $state(toMutableDraft(EQ.exactExprToBuilderState(untrack(() => qs.exact))));
    return draft;
  });
  let csDraft = $derived.by(() => (void qs.locale, qs.case_sensitive));
  const hasDlg = $derived(S.channelHasDialogue(bundle, qs.channel));
  const buildUrl = (st: T.TextSearchQueryState, cl = isCl) =>
    S.buildTextSearchUrl(st, {
      changelogMode: cl,
      hasChannelDialogue: S.channelHasDialogue(bundle, st.channel),
    });
  const keyPfx = $derived(buildUrl(qs));
  let pendingMode = $derived.by<S.SearchMode | null>(() => (void qs.mode, void keyPfx, null));
  let pendingSecondary = $derived.by(() => (void qs.secondary_locale, void keyPfx, false));
  const effMode = $derived<S.SearchMode>(pendingMode ?? qs.mode);
  const effQs = $derived<T.TextSearchQueryState>(
    pendingMode
      ? {
          ...qs,
          mode: pendingMode,
          text_sources: pendingMode === "key" ? qs.text_sources.slice(0, 1) : qs.text_sources,
        }
      : qs,
  );
  const modeLoading = $derived(pendingMode !== null);
  let keysHit = $derived.by<T.SearchHit | null>(() => (void keyPfx, null));
  let historyTarget = $derived.by<UI.HistoryTarget | null>(() => (void keyPfx, null));
  const latestHits = $derived.by(() => (void keyPfx, new SvelteSet<string>()));
  const expandedRefs = $derived.by(() => (void keyPfx, new SvelteSet<string>()));
  let loadedKeys = $state.raw<LoadedKeys | null>(null);

  const [dataLang, secLang] = $derived([
    BT.localeLang(qs.locale),
    BT.localeLang(qs.secondary_locale),
  ]);
  const [colonSep, otherLocale] = $derived([
    i18n.lang === "zh-Hans" ? "：" : ": ",
    BT.flipLocale(qs.locale),
  ]);
  const [isKeyMode, hasQuery] = $derived([effQs.mode === "key", S.hasActiveQuery(effQs)]);
  const liveRefsAllowed = $derived(isCl || S.scopeSupportsLiveRefs(qs.scope));
  const lastSeenAllowed = $derived(!isCl && S.scopeSupportsLastSeen(qs.scope));
  const activeCount = $derived(S.countActiveAdvancedFilters(effQs));
  const [dlgActive, excelActive] = $derived([S.hasDialogueFilters(qs), qs.excel_filename !== null]);
  const dlgDisabled = $derived(!liveRefsAllowed || !hasDlg || excelActive);
  const chName = $derived(i18n.t.channels[qs.channel]);
  const liveVersion = $derived(qs.channel === "BETA" ? bundle.latest_beta : bundle.latest_rel);
  const dlgHint = $derived(
    !liveRefsAllowed
      ? null
      : !hasDlg
        ? fmt(f.disabledInChannel, { channel: chName })
        : excelActive
          ? f.disabledByExcel
          : null,
  );
  const dlgAc = $derived({ optionLang: dataLang, disabled: dlgDisabled, hint: dlgHint });
  const speakerVal = $derived(
    qs.speaker_name ?? (qs.talk_role_id !== null ? `#${qs.talk_role_id}` : ""),
  );
  const isPool = $derived(Boolean(qs.collection_id && DF.isPoolCollectionId(qs.collection_id)));
  const containerVal = $derived.by(() => {
    if (isPool && qs.collection_id) return DU.getPoolLabel(qs.collection_id, i18n.t);
    const direct = p.activeContainerLabel ?? qs.collection_id;
    if (direct) return direct;
    if (qs.chapter_id !== null) return `${f.matchKinds.chapter} #${qs.chapter_id}`;
    return qs.activity_id !== null ? `${f.matchKinds.activity} #${qs.activity_id}` : "";
  });
  const lagMap = $derived(
    new Map(laggingTextSources(bundle, qs.channel).map((it) => [it.source, it])),
  );
  const chVersions = $derived(
    qs.channel === "REL" ? versions.filter((v) => v.channel === "REL") : versions,
  );
  const versionMinOpts = $derived([
    { value: "", label: f.rangeFrom },
    ...chVersions.map((v) => ({ value: v.label, label: v.label })),
  ]);
  const versionMaxOpts = $derived([
    { value: "", label: f.rangeTo },
    ...chVersions.map((v) => ({ value: v.label, label: v.label })),
  ]);
  const isVersionScope = $derived(qs.scope === "latest" || qs.scope === "snapshot");
  const latestCompactLabel = $derived(
    liveVersion ? fmt(s.scopeLatestCompact, { version: liveVersion }) : s.scopes.latest,
  );
  const activeVersionLabel = $derived(
    qs.scope === "snapshot" && qs.as_of_version
      ? fmt(s.scopeSnapshotCompact, { version: qs.as_of_version })
      : latestCompactLabel,
  );
  const scopeSelectVal = $derived(
    qs.scope === "snapshot" ? `snapshot:${qs.as_of_version ?? ""}` : "latest",
  );
  const scopeVersionOpts = $derived.by<readonly UI.SelectOption[]>(() => {
    const opts: UI.SelectOption[] = [
      {
        value: "latest",
        label: liveVersion
          ? fmt(s.scopeLatestWithVersion, { version: liveVersion })
          : s.scopes.latest,
      },
    ];
    const cur = qs.scope === "snapshot" ? qs.as_of_version : null;
    if (cur && cur === liveVersion) {
      opts.push({
        value: `snapshot:${liveVersion}`,
        label: fmt(s.scopeSnapshotCompact, { version: liveVersion }),
      });
    }
    for (const v of chVersions.toReversed()) {
      if (v.label === liveVersion) continue;
      opts.push({ value: `snapshot:${v.label}`, label: v.label, lang: "en" });
    }
    if (qs.scope === "snapshot" && (!cur || !opts.some((o) => o.value === scopeSelectVal))) {
      opts.push({
        value: scopeSelectVal,
        label: cur ?? s.scopes.snapshot,
        disabled: true,
      });
    }
    return opts;
  });
  const modeOpts = $derived(
    toOpts(isCl ? (["fuzzy", "exact"] as const) : (["fuzzy", "exact", "key"] as const), s.modes),
  );
  const sortOpts = $derived(
    toOpts(hasQuery ? (["relevance", ...BASE_SORTS] as const) : BASE_SORTS, s.sorts),
  );
  const sortVal = $derived(
    hasQuery ? (qs.sort ?? "relevance") : qs.sort && qs.sort !== "relevance" ? qs.sort : "newest",
  );
  const joinLabel = $derived(exactDraft.outerOp === "and" ? ex.joinOr : ex.joinAnd);
  const termCount = $derived(EQ.countBuilderTerms(exactDraft));
  const exactErr = $derived.by(() => {
    const { maxExactTerms: mt, maxQueryChars: mc } = p;
    const c = EQ.validateExactBuilder(exactDraft, qs.locale, csDraft, mt, mc);
    return c ? fmt(ex.errors[c], { max: c === "too_many_terms" ? mt : mc }) : null;
  });
  const hiddenInputs = $derived(
    (
      [
        ["channel", effQs.channel !== "REL" ? effQs.channel : ""],
        ["locale", effQs.locale !== "CHS" ? effQs.locale : ""],
        ["secondary", effQs.secondary_locale ? "1" : ""],
        ["mode", effQs.mode !== "fuzzy" ? effQs.mode : ""],
        ["op", !isSm.current && effQs.mode === "fuzzy" && opDraft !== "and" ? opDraft : ""],
        ["change", isCl && effQs.changelog && effQs.changelog !== "all" ? effQs.changelog : ""],
        ["scope", !isCl && effQs.scope !== "latest" ? effQs.scope : ""],
        ["as_of", !isCl && effQs.scope === "snapshot" ? (effQs.as_of_version ?? "") : ""],
      ] as const
    ).filter(([, v]) => v),
  );
  const help = $derived.by<readonly [string, readonly string[]]>(() => {
    const [h, v, fz] = [s.syntaxHelp, { locale: qs.locale, otherLocale }, effMode === "fuzzy"];
    const map = (xs: readonly string[]) => xs.map((it) => fmt(it, v));
    if (isKeyMode) return [fmt(h.keyTitle, v), map(h.keyItems)];
    const tails = [h.exactBrowse, h.fuzzyBrowse, h.exactBrowseChangelog, h.fuzzyBrowseChangelog];
    const items = [...map(fz ? h.fuzzyItems : h.exactItems), tails[+fz + 2 * +isCl]!];
    return [fmt(fz ? h.fuzzyTitle : h.exactTitle, v), items];
  });
  const activeChips = $derived.by<readonly Chip[]>(() => {
    const {
      text_sources: ts,
      ref_kinds: rks,
      first_seen_min: mn,
      first_seen_max: mx,
      last_seen_min: lsMn,
      last_seen_max: lsMx,
    } = effQs;
    const out: Chip[] = (isKeyMode ? ts.slice(0, 1) : ts).map((src) => [
      `source-${src}`,
      f.textSources,
      src,
      { text_sources: ts.filter((x) => x !== src) },
      "en",
    ]);
    if (isKeyMode) return out;
    if (liveRefsAllowed) {
      for (const rk of rks)
        out.push([
          `ref-${rk}`,
          f.refKinds,
          f.refKindLabels[rk],
          { ref_kinds: rks.filter((x) => x !== rk) },
        ]);
    }
    if (mn || mx) {
      const pfx = qs.first_seen_kind === "pair" ? f.firstSeenPair : f.firstSeenValue;
      out.push(["version-range", pfx, `${mn ?? f.anyVersion} → ${mx ?? f.anyVersion}`, NO_VER]);
    }
    if (lastSeenAllowed && (lsMn || lsMx)) {
      out.push([
        "last-seen-range",
        f.lastSeen,
        `${lsMn ?? f.anyVersion} → ${lsMx ?? f.anyVersion}`,
        NO_LS,
      ]);
    }
    if (liveRefsAllowed && speakerVal)
      out.push([
        "speaker",
        f.speaker,
        speakerVal,
        NO_SPK,
        qs.speaker_name !== null ? dataLang : "en",
      ]);
    if (liveRefsAllowed && containerVal) {
      const l = !isPool && p.activeContainerLabel !== null ? dataLang : undefined;
      out.push(["container", f.container, containerVal, NO_CON, l]);
    }
    if (liveRefsAllowed && qs.excel_filename)
      out.push(["excel", f.excelFile, qs.excel_filename, { excel_filename: null }, "en"]);
    return out;
  });
  const [shownHits, total] = $derived([response?.hits ?? [], response?.total ?? 0]);
  const { page, limit } = $derived(qs);
  const maxPages = $derived(
    p.maxSearchOffset !== null && limit > 0
      ? Math.max(1, Math.ceil(p.maxSearchOffset / limit))
      : null,
  );
  const matchedPages = $derived(limit > 0 ? Math.max(1, Math.ceil(total / limit)) : 1);
  const summaryText = $derived.by(() => {
    if (!total) return r.summaryZero;
    if (!shownHits.length || !response) return fmt(r.summaryTotal, { total: num(total) });
    const start = num(response.offset + 1);
    const end = num(response.offset + shownHits.length);
    const vars = { start, end, total: num(total) };
    return !isKeyMode && p.maxSearchOffset !== null && total > p.maxSearchOffset
      ? fmt(r.summaryRangeCapped, { ...vars, cap: num(p.maxSearchOffset) })
      : fmt(r.summaryRange, vars);
  });

  const drawerKey = $derived(
    keysHit ? S.buildDocKeysHelperUrl(keysHit, qs, bundle.short_sha, 0, 1, hasDlg) : null,
  );
  const activeLoaded = $derived(drawerKey && loadedKeys?.key === drawerKey ? loadedKeys : null);
  const drawerKeys = $derived<readonly HKey[]>(
    keysHit ? [...keysHit.keys, ...(activeLoaded?.extra ?? [])] : [],
  );
  const drawerTotal = $derived(keysHit ? (activeLoaded?.total ?? keysHit.total_key_count) : 0);
  const getKeysWin = (shown: number, tot: number) =>
    keysHit ? computeDocKeysWindow(shown, keysHit.keys.length, tot, p.maxDocKeysOffset) : null;
  const initKeysWin = $derived(
    keysHit ? getKeysWin(keysHit.keys.length, keysHit.total_key_count) : null,
  );
  const keysWin = $derived(getKeysWin(drawerKeys.length, drawerTotal));
  const keysInitLoading = $derived(
    Boolean(keysHit && !activeLoaded && (initKeysWin?.nextBatchSize ?? 0) > 0),
  );
  const keysLoading = $derived(keysInitLoading || activeLoaded?.status === "loading");
  const canLoadMoreKeys = $derived(
    Boolean(keysWin && keysWin.nextBatchSize > 0 && !activeLoaded?.exhausted),
  );
  const drawerDupes = $derived(
    keysHit
      ? DU.buildDuplicateNodeRefKeys(drawerKeys.flatMap((k) => k.dialogue_refs ?? []))
      : new Set<string>(),
  );
  const loadMoreLabel = $derived.by(() => {
    if (!keysWin || keysWin.nextBatchSize <= 0) return "";
    const { nextBatchSize: n, browsableRemaining: rem, browsableTotal: cap } = keysWin;
    const msg = [kd.loadMore, kd.loadMoreFinal, kd.loadMoreCapped, kd.loadMoreFinalCapped][
      +(n >= rem) + 2 * +keysWin.isTruncatedByCap
    ]!;
    return fmt(msg, { count: num(n), remaining: num(rem), cap: num(cap) });
  });

  async function fetchKeysBatch(isInitial: boolean): Promise<void> {
    const [hit, key, w] = [keysHit, drawerKey, isInitial ? initKeysWin : keysWin];
    const skip = !isInitial && (keysLoading || activeLoaded?.exhausted);
    if (!hit || !key || !w || w.nextBatchSize <= 0 || skip) return;
    const [extra, total] = isInitial
      ? ([[] as readonly HKey[], null] as const)
      : ([activeLoaded?.extra ?? [], activeLoaded?.total ?? null] as const);
    const set = (ov: Partial<LoadedKeys>) =>
      (loadedKeys = { key, extra, total, exhausted: false, status: "idle", ...ov });
    abortKeys();
    const ac = (keysAc = new AbortController());
    if (!isInitial) set({ status: "loading" });
    try {
      const off = hit.keys.length + extra.length;
      const url = S.buildDocKeysHelperUrl(hit, qs, bundle.short_sha, off, w.nextBatchSize, hasDlg);
      const data = await UI.fetchJson<T.DocKeysResponse>(url, ac.signal);
      if (ac.signal.aborted || destroyed || drawerKey !== key) return;
      const seen = new Set([...hit.keys, ...extra].map((k) => k.text_key));
      const fresh = data.keys.filter((k) => !seen.has(k.text_key));
      const [nextE, exhausted] = [
        fresh.length ? [...extra, ...fresh] : extra,
        !data.keys.length || !fresh.length,
      ];
      set({ extra: nextE, total: data.total, exhausted });
    } catch {
      if (!ac.signal.aborted && !destroyed && drawerKey === key) set({ status: "error" });
    } finally {
      if (keysAc === ac) keysAc = null;
    }
  }
  const syncKeysDrawer: Attachment<HTMLDivElement> = (el) => {
    if (keysHit) el.scrollTop = 0;
    if (drawerKey && (initKeysWin?.nextBatchSize ?? 0) > 0)
      void untrack(() => fetchKeysBatch(true));
    return abortKeys;
  };
  const closeKeysDrawer = () => (abortKeys(), (loadedKeys = null), cb.reset(), (keysHit = null));
  const patch = (ov: Partial<T.TextSearchQueryState>, preserveScroll = false, resetPage = true) => {
    const next: T.TextSearchQueryState = { ...effQs, ...(resetPage ? { page: 1 } : {}), ...ov };
    historyTarget = keysHit = null;
    router.get(buildUrl(next), undefined, { preserveState: true, preserveScroll });
  };
  const fPatch = (ov: Partial<T.TextSearchQueryState>, reset = true) => patch(ov, true, reset);
  const onlyRef = (k: S.RefKind) => qs.ref_kinds.filter((rk) => rk === k);
  const openHistory = (h: Hit, textKey: string) => {
    loadHistoryDrawer();
    const { text_source: textSource, locale } = h;
    const [secondaryLocale, channel] = [qs.secondary_locale, qs.channel];
    historyTarget = { textKey, textSource, locale, secondaryLocale, channel };
  };
  const rmGroup = (id: string) =>
    exactDraft.groups.length > 1
      ? () => {
          const i = exactDraft.groups.findIndex((x) => x.id === id);
          if (i >= 0 && exactDraft.groups.length > 1) exactDraft.groups.splice(i, 1);
        }
      : undefined;
  const addGroup = () => exactDraft.groups.push({ id: EQ.createGroupId(), terms: [""] });
  const addExclude = () => exactDraft.exclude.push("");
  const resetEx = () =>
    Object.assign(exactDraft, toMutableDraft(EQ.createEmptyExactBuilderState()));
  const onOuter = (outerOp: EQ.ExactOuterOp) => (exactDraft.outerOp = outerOp);
  const clearRel = (empty: boolean) => (empty && qs.sort === "relevance" ? null : qs.sort);
  function submitExact(): void {
    if (exactErr !== null) return;
    const exact = EQ.builderStateToExactExpr(exactDraft);
    patch({
      exact,
      case_sensitive: qs.locale === "EN" ? csDraft : false,
      sort: clearRel(exact === null),
    });
  }
  const onTermKey = (ev: KeyboardEvent) => {
    if (ev.key === "Enter" && !isImeKey(composing, ev)) {
      ev.preventDefault();
      submitExact();
    }
  };
  function handleSubmit(ev: SubmitEvent): void {
    ev.preventDefault();
    if (effMode === "fuzzy")
      patch({ q: qDraft, operator: opDraft, sort: clearRel(!qDraft.trim()) });
    else if (effMode === "exact") submitExact();
    else patch({ key: keyDraft.trim() });
  }
  const buildPageUrl = (pg: number) => buildUrl({ ...qs, page: pg });
  const onHelpOut = ({ relatedTarget: t }: FocusEvent) => {
    if (!helpOpen || !helpPopoverEl || !(t instanceof Node)) return;
    if (!helpPopoverEl.contains(t) && t !== helpTriggerEl) helpPopoverEl.hidePopover();
  };
  const onHelpTog = (ev: ToggleEvent) => (helpOpen = ev.newState === "open");
  const refOff = (k: S.RefKind) =>
    !liveRefsAllowed ||
    (k === "dialogue" ? dlgDisabled : k === "excel" ? dlgActive : dlgActive || excelActive);
  const acFetch =
    <V>(ep: string, extra?: Record<string, string>) =>
    (q: string, sig: AbortSignal) => {
      const params = { q, channel: qs.channel, limit: 10, ...extra };
      const url = S.buildHelperUrl(`/_internal/autocomplete/${ep}`, params, bundle.short_sha);
      return UI.fetchJson<{ readonly items: readonly V[] }>(url, sig).then((d) => d.items);
    };
  const mapCol = (it: T.CollectionSearchHit) =>
    DF.mapCollectionHit(it, i18n.t, { channel: qs.channel, locale: qs.locale });
  const colMeta = (it: T.CollectionSearchHit) => {
    const m = mapCol(it);
    return (
      [m?.metaPrefix, m?.metaDataTitle, m?.metaCode].filter(Boolean).join(" · ") ||
      f.matchKinds.collection
    );
  };
  const colKey = (it: T.CollectionSearchHit) =>
    `${it.match_kind}:${it.collection_id ?? it.chapter_id ?? it.activity_id ?? it.title ?? ""}`;
  const selectCol = (it: T.CollectionSearchHit) => {
    const m =
      it.match_kind === "collection"
        ? it.collection_id && { collection_id: it.collection_id }
        : it.match_kind === "chapter"
          ? it.chapter_id != null && { chapter_id: it.chapter_id }
          : it.activity_id != null && { activity_id: it.activity_id };
    if (m) fPatch({ ...NO_CON, ref_kinds: onlyRef("dialogue"), ...m });
  };
  const buildRefChips = (hit: Hit, k: HKey, dupes: StrSet) => {
    const baseU = { channel: qs.channel, locale: hit.locale, secondaryLocale: qs.secondary_locale };
    const exChips = (k.excel_refs ?? []).map((ref, i) => {
      const id = `excel-${i}-${ref.filename}-${ref.first_line}`;
      const href = buildExcelRefUrl(ref, baseU);
      const label = `${ref.filename} :${ref.first_line}`;
      return { id, kind: "excel" as const, href, label, matchCount: ref.match_count ?? 1 };
    });
    const dlChips = (k.dialogue_refs ?? []).map((ref, i) => {
      const speaker = formatDialogueSpeaker(ref);
      const { collection_id: cid, dialog_node_id: nid } = ref;
      const disambiguateConv = nid != null && dupes.has(`${cid}#${nid}`);
      const href = DU.buildDialogueRefUrl(ref, { ...baseU, textKey: k.text_key, disambiguateConv });
      const id = `dlg-${i}-${cid}-${nid ?? ref.conversation_key ?? i}`;
      const speakerTooltip = buildSpeakerTooltip(speaker, i18n.lang, i18n.t);
      const [container, isUi] = [
        formatContainer(ref),
        DF.isPoolCollectionKind(ref.collection_kind),
      ];
      return { id, kind: "dialogue" as const, href, speaker, speakerTooltip, container, isUi };
    });
    return [...exChips, ...dlChips];
  };
  const outerOpts = $derived([
    { value: "and" as const, label: ex.outerAnd },
    { value: "or" as const, label: ex.outerOr },
  ]);
  const clOpts = $derived(toOpts(CHANGELOG_OPTS, s.changelogFilter));
  const fuzzyOps = $derived([
    { value: "and" as const, label: s.fuzzyOpAnd },
    { value: "or" as const, label: s.fuzzyOpOr },
  ]);
  const onLoc = (locale: S.Locale) => {
    if (locale === qs.locale) return;
    const secondary_locale = qs.secondary_locale ? BT.flipLocale(locale) : null;
    const case_sensitive = locale === "CHS" ? false : qs.case_sensitive;
    fPatch({ locale, secondary_locale, case_sensitive });
  };
  const onSecTog = () => {
    const req = ++secReqSeq;
    pendingSecondary = true;
    const next: T.TextSearchQueryState = {
      ...effQs,
      secondary_locale: qs.secondary_locale ? null : otherLocale,
    };
    historyTarget = keysHit = null;
    const clearPending = () => {
      if (req === secReqSeq) pendingSecondary = false;
    };
    router.get(buildUrl(next), undefined, {
      preserveState: true,
      preserveScroll: true,
      onFinish: clearPending,
      onCancel: clearPending,
      onError: clearPending,
    });
  };
  const onMode = (mode: S.SearchMode) => {
    const req = ++modeReqSeq;
    pendingMode = mode;
    historyTarget = keysHit = null;
    const next: T.TextSearchQueryState = {
      ...qs,
      page: 1,
      mode,
      text_sources: mode === "key" ? qs.text_sources.slice(0, 1) : qs.text_sources,
    };
    const clearPending = () => {
      if (req === modeReqSeq) pendingMode = null;
    };
    router.get(buildUrl(next), undefined, {
      preserveState: true,
      preserveScroll: false,
      onFinish: clearPending,
      onCancel: clearPending,
      onError: clearPending,
    });
  };
  const onCl = (changelog: S.ChangelogFilter) => fPatch({ changelog });
  const onSort = (v: string) => fPatch({ sort: v as S.SearchSort });
  const onOp = (v: string) => {
    const next = v as T.TextSearchQueryState["operator"];
    opDraft = next;
    if (!isSm.current && qs.q.trim() && qDraft === qs.q) fPatch({ operator: next });
  };
  const onCs = (e: InEv) => (csDraft = e.currentTarget.checked);
  const onScope = (scope: S.TextScope) => {
    if (scope === qs.scope) return;
    fPatch({
      scope,
      as_of_version: null,
      ...(S.scopeSupportsLiveRefs(scope) ? {} : NO_LIVE_REFS),
      ...(S.scopeSupportsLastSeen(scope) ? {} : NO_LS),
    });
  };
  const onAsOf = (v: string) => {
    if (!v || (qs.scope === "snapshot" && v === qs.as_of_version)) return;
    fPatch({ scope: "snapshot", as_of_version: v, ...NO_LIVE_REFS, ...NO_LS });
  };
  const onScopeSelect = (val: string) => {
    if (val.startsWith("snapshot:")) {
      const ver = val.slice("snapshot:".length);
      if (ver) onAsOf(ver);
      return;
    }
    onScope(val as S.TextScope);
  };
  const togTray = () => (trayOpen = !trayOpen);
  const onQIn = (ev: InEv) =>
    effMode === "fuzzy" ? (qDraft = ev.currentTarget.value) : (keyDraft = ev.currentTarget.value);
  const onQClr = () => (effMode === "fuzzy" ? (qDraft = "") : (keyDraft = ""));
  const spkFetch = $derived(acFetch<T.SpeakerSummary>("speakers", { locale: qs.locale }));
  const colFetch = $derived(
    acFetch<T.CollectionSearchHit>("collections", { locale: qs.locale, include_series: "0" }),
  );
  const exFetch = $derived(acFetch<string>("excel-files"));
  const spkName = (it: T.SpeakerSummary) => it.name;
  const spkMeta = (it: T.SpeakerSummary) => DF.formatSpeakerCountMeta(it, i18n.t, num);
  const colLabel = (it: T.CollectionSearchHit) => mapCol(it)?.label ?? "";
  const onSpk = (it: T.SpeakerSummary) =>
    fPatch({ speaker_name: it.name, talk_role_id: null, ref_kinds: onlyRef("dialogue") });
  const onEx = (it: string) => fPatch({ excel_filename: it, ref_kinds: onlyRef("excel") });
  const clrSpk = () => speakerVal && fPatch(NO_SPK);
  const clrCol = () => containerVal && fPatch(NO_CON);
  const clrEx = () => excelActive && fPatch({ excel_filename: null });
  const setComp = (v: boolean) => () => (composing = v);
  const [oncompositionstart, onblur] = [setComp(true), setComp(false)];
  const TERM_H = { type: "text", class: TERM_IN, oncompositionstart, onblur } as const;
  const H_OUT = { onfocusout: onHelpOut };
  const HELP_BTNA = { ...BTN, "data-variant": "subtle", ...H_OUT, class: HELP_TRIG };
  const HELP_POPA = { popover: "auto", role: "dialog", ...H_OUT, class: HELP_POP } as const;
  const helpTtlId = `${helpId}-title`;
  const hIdA = { popovertarget: helpId, "aria-controls": helpId };
  const hPopA = { ...HELP_POPA, id: helpId, "aria-labelledby": helpTtlId, ontoggle: onHelpTog };
  const formAct = $derived(isCl ? "/changelog/text" : "/text");
  const modeSegA = $derived({ options: modeOpts, value: effMode, onSelect: onMode });
  const outSegA = $derived({ options: outerOpts, value: exactDraft.outerOp, onSelect: onOuter });
  const clSegA = $derived({ options: clOpts, value: qs.changelog ?? "all", onSelect: onCl });
  const sortSel = $derived({ id: "filter-sort", value: sortVal, options: sortOpts });
  const opSel = $derived({ name: "op", value: opDraft, options: fuzzyOps, class: "shrink-0" });
  const opAria = $derived(`${s.fuzzyOpAnd} / ${s.fuzzyOpOr}`);
  const qPh = $derived.by(() => {
    const k =
      effMode === "fuzzy"
        ? isCl
          ? s.fuzzyChangelogPlaceholder
          : s.fuzzyPlaceholder
        : s.keyPlaceholder;
    return fmt(k, { locale: qs.locale });
  });
  const qInA = $derived({
    name: effMode === "fuzzy" ? "q" : "key",
    value: effMode === "fuzzy" ? qDraft : keyDraft,
  });
  const Q_IN_H = {
    oninput: onQIn,
    onclear: onQClr,
    class: "min-w-0 flex-1 [&_input]:h-10 sm:[&_input]:h-8",
  };
  const mobileToolsCount = $derived(activeCount + Number(effMode === "fuzzy" && opDraft !== "and"));
  const badgeCount = $derived(isSm.current ? activeCount : mobileToolsCount);
  const trayC = $derived(trayOpen ? "search-filter-tray" : undefined);
  const trayV = $derived(trayOpen || badgeCount > 0 ? "accent" : undefined);
  const trayLbl = $derived(badgeCount > 0 ? UI.parenCount(cm.filters, badgeCount) : cm.filters);
  const trayA = $derived({ ...BTN, "aria-expanded": trayOpen, "aria-controls": trayC });
  const chipBtn = (on: boolean, onclick: VoidFn, cls: string, act = on) => {
    const d = act ? "" : undefined;
    return { ...BTN, "aria-pressed": on, "data-active": d, onclick, class: cls };
  };
  const srcBtnA = (src: S.TextSource, on: boolean, lag: unknown) => {
    const title = lag
      ? formatLaggingTextSource(lag as never, f.textSourceLabels, f.sourceLagItem)
      : undefined;
    const click = () =>
      fPatch({ text_sources: toggleOrd(qs.text_sources, TEXT_SOURCES, src, isKeyMode) });
    const cls = cn("ui-toggle-chip font-mono", !on && Boolean(lag) && "border-warning-border/80");
    return { ...chipBtn(on, click, cls), title };
  };
  const refBtnA = (k: S.RefKind) => {
    const [disabled, on] = [refOff(k), qs.ref_kinds.includes(k)];
    const click = () => !disabled && fPatch({ ref_kinds: toggleOrd(qs.ref_kinds, REF_KINDS, k) });
    return { ...chipBtn(on, click, "ui-toggle-chip", on && !disabled), disabled };
  };
  const verSel = (b: "min" | "max", val: string | null) => {
    const [id, value, options] = [
      `filter-version-${b}`,
      val ?? "",
      b === "min" ? versionMinOpts : versionMaxOpts,
    ];
    const ariaLabel = b === "min" ? f.versionMin : f.versionMax;
    const onchange = (v: string) =>
      fPatch({
        first_seen_kind: "value",
        ...(b === "min" ? { first_seen_min: v || null } : { first_seen_max: v || null }),
      });
    return { ...V_BASE, id, value, options, ariaLabel, onchange };
  };
  const lsSel = (b: "min" | "max", val: string | null) => {
    const [id, value, options] = [
      `filter-last-seen-${b}`,
      val ?? "",
      b === "min" ? versionMinOpts : versionMaxOpts,
    ];
    const ariaLabel = b === "min" ? f.versionMin : f.versionMax;
    const onchange = (v: string) =>
      fPatch(b === "min" ? { last_seen_min: v || null } : { last_seen_max: v || null });
    return { ...V_BASE, id, value, options, ariaLabel, onchange };
  };
  function acM(id: string, label: string, placeholder: string, value: string) {
    return { id, label, placeholder, value };
  }
  const spkAc = $derived(acM("filter-speaker-input", f.speaker, f.speakerPlaceholder, speakerVal));
  const colAc = $derived(
    acM("filter-container-input", f.container, f.containerPlaceholder, containerVal),
  );
  const exAc = $derived(
    acM("filter-excel-input", f.excelFile, f.excelPlaceholder, qs.excel_filename ?? ""),
  );
  const exDisabled = $derived(!liveRefsAllowed || dlgActive);
  const exHint = $derived(!liveRefsAllowed ? null : dlgActive ? f.disabledByDialogue : null);
  const exOpt = $derived({ optionLang: "en", disabled: exDisabled, hint: exHint });
  const spk1 = { getItemKey: spkName, getItemLabel: spkName, getItemMeta: spkMeta };
  const spk2 = { onSelect: onSpk, onClear: clrSpk };
  const col1 = { getItemKey: colKey, getItemLabel: colLabel, getItemMeta: colMeta };
  const col2 = { onSelect: selectCol, onClear: clrCol };
  const exFn = $derived({ fetchItems: exFetch, onSelect: onEx, onClear: clrEx });
  const togRef = (k: string) => () =>
    expandedRefs.has(k) ? expandedRefs.delete(k) : expandedRefs.add(k);
  const setHitMode = (k: string) => (v: Dm) =>
    v === "latest" ? latestHits.add(k) : latestHits.delete(k);
  const priCopy = (h: Hit, k: string) =>
    BT.localeCopy(cb, `text:${k}:primary`, h.locale, h.text, PRI_CP);
  const moreKeys = () => void fetchKeysBatch(false);
  const isLiveInChannel = (item: {
    readonly in_latest_rel: boolean;
    readonly in_latest_beta: boolean;
  }) => isItemLiveInChannel(item, qs.channel);
  const deferKey = (i: number) => i >= DOC_KEYS_DEFER_AFTER_INDEX;
  const errKeys = $derived(fmt(cm.loadError, { target: kd.title }));
  function keyInfo(hit: Hit, k: HKey, dupes: StrSet, scope: string, alt?: Alt, dm: Dm = "diff") {
    const priLang = BT.localeLang(hit.locale);
    const [secLoc, expKey] = [qs.secondary_locale, `${scope}:${k.text_key}`];
    const altMod = alt?.change?.kind === "modified" ? alt.change : null;
    const blocks = altMod?.diff ?? [];
    const showAltDiff = Boolean(qs.changelog && dm === "diff" && blocks.length);
    let altDiff = null;
    if (alt) {
      const { text, rubies } = alt;
      const [oldRubies, oldHighlights] = [altMod?.old_rubies, altMod?.old_text_highlights ?? []];
      const [lang, textSize] = [secLang, "xs" as const];
      altDiff = { blocks, text, rubies, oldRubies, oldHighlights, lang, textSize };
    }
    const [exp, chips] = [expandedRefs.has(expKey), buildRefChips(hit, k, dupes)];
    return { priLang, secLoc, showAltDiff, expKey, exp, chips, altDiff };
  }
  function hitInfo(hit: Hit, hitKey: string) {
    const [lang, sec] = [BT.localeLang(hit.locale), collectSharedSecondary(hit.keys)];
    const title = hit.keys[0]?.readable_title ?? null;
    const secTitle = qs.secondary_locale ? (sec.shared?.readable_title ?? null) : null;
    const mod = hit.change?.kind === "modified" ? hit.change : null;
    const blocks = mod?.diff ?? [];
    const mainD = blocks.length > 0 || (qs.secondary_locale !== null && hasMod(sec.shared?.change));
    const diffK = qs.secondary_locale !== null && qs.changelog !== null;
    const anyD = mainD || (diffK && [...sec.differingByKey.values()].some((a) => hasMod(a.change)));
    const mode: Dm = latestHits.has(hitKey) ? "latest" : "diff";
    const rem = Math.max(0, hit.total_key_count - hit.keys.length);
    const dupes = DU.buildDuplicateNodeRefKeys(hit.keys.flatMap((k) => k.dialogue_refs ?? []));
    const { locale: primaryLocale, text, rubies } = hit;
    const [highlights, rubyHighlights] = [hit.text_highlights ?? [], hit.ruby_highlights ?? []];
    const [oldRubies, oldHighlights] = [mod?.old_rubies, mod?.old_text_highlights ?? []];
    const d1 = { blocks, text, rubies, oldRubies, lang };
    const d2 = { highlights, rubyHighlights, oldHighlights };
    const b1 = { primaryLocale, primaryText: text, primaryRubies: rubies };
    const b2 = { primaryHighlights: highlights, primaryRubyHighlights: rubyHighlights };
    const copy = [cb, `text:${hitKey}`] as const;
    const b3 = { secondary: sec.shared, secondaryLocale: qs.secondary_locale, copy };
    const bDiff = { primaryOldRubies: oldRubies, primaryOldHighlights: oldHighlights };
    return { lang, sec, title, secTitle, mainD, anyD, mode, rem, dupes, d1, d2, b1, b2, b3, bDiff };
  }
  const drawerInfo = $derived.by(() => {
    if (!keysHit) return null;
    const dLang = BT.localeLang(keysHit.locale);
    const dTitle = keysHit.keys[0]?.readable_title ?? null;
    const dPreview = keysHit.text.slice(0, 320).replace(/\s+/g, " ").trim();
    const tpl =
      keysWin?.isTruncatedByCap && !keysWin.isCapReached ? kd.countSummaryCapped : kd.countSummary;
    const [shown, tot] = [num(drawerKeys.length), num(drawerTotal)];
    const cap = num(keysWin?.browsableTotal ?? drawerTotal);
    const countText = fmt(tpl, { shown, total: tot, cap });
    const capNotice = keysWin?.isCapReached ? fmt(kd.capReachedNotice, { cap, total: tot }) : "";
    return { dLang, dTitle, dPreview, countText, capNotice, scope: `d:${keysHit.doc_id}` };
  });
  const drwA = $derived({ open: keysHit !== null, onClose: closeKeysDrawer });
  const khA = $derived({ target: historyTarget, versions, shortSha: bundle.short_sha });
  const effError = $derived(modeLoading ? null : error);
  const capOver = $derived(effError !== null && !isKeyMode && maxPages !== null && page > maxPages);
  const capMsg = $derived(
    maxPages !== null && p.maxSearchOffset !== null
      ? ([
          fmt(r.capOverflowTitle, { page: num(page), cap: num(p.maxSearchOffset) }),
          fmt(r.capOverflowBody, { limit: num(limit), maxPage: num(maxPages) }),
        ] as const)
      : null,
  );
  const oorMsg = $derived([
    fmt(cm.pageOutOfRange, { page: num(page) }),
    fmt(r.pageOutOfRangeBody, { total: num(total), maxPage: num(matchedPages), limit: num(limit) }),
  ] as const);
  const pageBtns = (lastPage: number) => [
    ...(lastPage > 1
      ? [[lastPage, fmt(r.goToLastBrowsablePage, { page: num(lastPage) }), true] as const]
      : []),
    [1, cm.backToFirstPage, false] as const,
  ];
  const showKeyPrompt = $derived(
    effError === null &&
      isKeyMode &&
      (response === null || (pendingMode === "key" && !keyDraft.trim())),
  );
  const showModeLoading = $derived(
    effError === null && !isKeyMode && response === null && modeLoading,
  );
  const closeHist = () => (historyTarget = null);
</script>

{#snippet submitBtn()}
  <button type="submit" data-variant="primary" class="ui-btn h-10 px-3 sm:h-8">
    <Ic.Search class="size-4" />{i18n.t.portal.searchSubmit}
  </button>
{/snippet}
{#snippet plusBtn(label: string, onclick: VoidFn, mono = false)}
  <button {...BTN} data-size="sm" {onclick} class={mono ? PLUS_M : PLUS_D}>
    <Plus class={mono ? "size-3" : "size-3.5"} />{label}
  </button>
{/snippet}
{#snippet termRow(isNot: boolean, terms: string[], onRemove?: VoidFn)}
  {const ph = $derived(
    fmt(isNot ? ex.excludePlaceholder : ex.termPlaceholder, { locale: qs.locale }),
  )}
  {const mk = $derived(isNot ? 0 : 1)}
  <div class="flex flex-col gap-3 p-2.5 sm:flex-row sm:items-start sm:gap-2">
    <div class="flex items-center justify-between gap-2 sm:contents">
      <span class={cn(isNot ? NOT_B : MAT_B, "sm:order-1 sm:mt-1")}>
        {isNot ? ex.notBadge : ex.matchBadge}
      </span>
      {#if onRemove}
        <div class="shrink-0 sm:order-3 sm:mt-0.5">
          {@render UI.iconBtn(Trash, ex.removeGroup, onRemove, DEL_C, false, "md")}
        </div>
      {/if}
    </div>
    <div
      class="flex min-w-0 flex-1 flex-col gap-2 sm:order-2 sm:flex-row sm:flex-wrap sm:items-center sm:gap-1.5"
    >
      {#each terms as term, idx (idx)}
        {#if !isNot && idx > 0}<span class="ui-meta font-medium select-none">{joinLabel}</span>{/if}
        <div class="flex w-full min-w-0 items-center gap-1.5 sm:inline-flex sm:w-auto sm:gap-1">
          <input
            {...TERM_H}
            onkeydown={onTermKey}
            value={term}
            placeholder={ph}
            aria-label={ph}
            oninput={(e) => (terms[idx] = e.currentTarget.value)}
            oncompositionend={(e) => ((composing = false), (terms[idx] = e.currentTarget.value))}
          />
          {#if terms.length > mk}
            {@render UI.iconBtn(
              Ic.X,
              ex.removeTerm,
              () => {
                if (terms.length > mk) terms.splice(idx, 1);
              },
              RM_TERM_C,
              false,
              "md",
            )}
          {/if}
        </div>
      {/each}
      <div class="self-start sm:self-auto">
        {@render plusBtn(isNot ? ex.notBadge : joinLabel, () => terms.push(""), true)}
      </div>
    </div>
  </div>
{/snippet}
{#snippet exactBuilder()}
  {#if exactDraft.unsupportedCustomExpr !== null}
    <div class="flex flex-col gap-2.5">
      <div class="ui-panel-subtle ui-between gap-3 border-border p-3 text-xs">
        <div class="flex min-w-0 items-start gap-2">
          <Ic.Info class="mt-0.5 size-4 shrink-0 text-primary" />
          <p class="leading-relaxed text-foreground">{ex.customExprBanner}</p>
        </div>
        <button {...BTN} data-size="sm" onclick={resetEx} class="ui-btn">
          <RotateCcw class="size-3.5" />{ex.resetBuilder}
        </button>
      </div>
      <div class="flex justify-end">{@render submitBtn()}</div>
    </div>
  {:else}
    {const csDis = $derived(qs.locale === "CHS")}
    {const csChk = $derived(csDraft && qs.locale === "EN")}
    {const tcTone = $derived(termCount > p.maxExactTerms ? "del" : undefined)}
    <div class="flex flex-col gap-2.5">
      {#if exactDraft.groups.length >= 2 || exactDraft.outerOp === "or"}
        <UI.SegmentedToggle
          {...outSegA}
          ariaLabel={ex.matchBadge}
          size="md"
          class="w-full max-w-full sm:w-fit"
          buttonClass="h-auto min-h-7 flex-1 py-1 sm:flex-none"
        />
      {/if}
      <div class="ui-panel-subtle divide-y divide-border-subtle border-border">
        {#each exactDraft.groups as g (g.id)}
          {@render termRow(false, g.terms, rmGroup(g.id))}
        {/each}
        {#if exactDraft.exclude.length}
          {@render termRow(true, exactDraft.exclude)}
        {/if}
      </div>
      {#if exactErr}{@render UI.errorAlert(exactErr, { compact: true })}{/if}
      <div
        class="flex flex-col gap-2.5 sm:flex-row sm:flex-wrap sm:items-center sm:justify-between"
      >
        <div class="ui-row text-[0.8125rem] md:text-xs">
          {@render plusBtn(ex.addGroup, addGroup)}
          {#if !exactDraft.exclude.length}{@render plusBtn(ex.addExclude, addExclude)}{/if}
          <label class={csDis ? CS_DIS : CS_EN}>
            <input type="checkbox" checked={csChk} disabled={csDis} onchange={onCs} class={CS_IN} />
            {ex.caseSensitive}
          </label>
        </div>
        <div class="flex items-center justify-between gap-2 sm:justify-end">
          <span class="ui-badge py-0.5 font-mono text-xs" data-tone={tcTone}>
            {fmt(ex.termCount, { count: termCount, max: p.maxExactTerms })}
          </span>
          {@render submitBtn()}
        </div>
      </div>
    </div>
  {/if}
{/snippet}
{#snippet helpPopover()}
  <button bind:this={helpTriggerEl} {...HELP_BTNA} {...hIdA} aria-expanded={helpOpen}>
    <CircleQuestionMark class="size-3.5 shrink-0" />{s.syntaxHelp.buttonLabel}
  </button>
  <div bind:this={helpPopoverEl} {...hPopA}>
    <div class="flex items-center justify-between gap-2 border-b border-border-subtle pb-2">
      <span id={helpTtlId} class="font-semibold text-foreground">{help[0]}</span>
      <button {...HIDE_A} popovertarget={helpId} aria-label={cm.close} title={cm.close}>
        <Ic.X class="size-4 sm:size-3.5" />
      </button>
    </div>
    <ul class={HELP_UL}>
      {#each help[1] as item, idx (idx)}<li>{item}</li>{/each}
    </ul>
  </div>
{/snippet}
{#snippet searchForm()}
  <search>
    <form action={formAct} method="GET" onsubmit={handleSubmit} class="flex flex-col gap-3">
      {#each hiddenInputs as [name, value] (name)}<input type="hidden" {name} {value} />{/each}
      {#if effMode === "exact"}
        {@render exactBuilder()}
      {:else}
        <div class="flex items-center gap-2">
          <UI.SearchInput
            {...qInA}
            {...Q_IN_H}
            maxlength={p.maxQueryChars}
            ariaLabel={qPh}
            placeholder={qPh}
          />
          {#if isSm.current && effMode === "fuzzy"}
            {@render UI.selectField({ ...opSel, ariaLabel: opAria, onchange: onOp })}
          {/if}
          {@render submitBtn()}
        </div>
      {/if}
    </form>
  </search>
{/snippet}
{#snippet filterTray()}
  <div
    id="search-filter-tray"
    class="ui-panel-subtle ui-stack rounded-xl border-border p-3.5 sm:p-4"
  >
    {#if !isSm.current && effMode === "fuzzy"}
      <div class="ui-between gap-2 border-b border-border-subtle pb-3">
        <span class="text-[0.8125rem] font-semibold text-foreground">{f.fuzzyMatchMode}</span>
        <UI.SegmentedToggle
          options={fuzzyOps}
          value={opDraft}
          onSelect={onOp}
          ariaLabel={f.fuzzyMatchMode}
          size="sm"
        />
      </div>
    {/if}
    <div class="ui-stack-sm">
      <div class="ui-between">
        <span class="text-[0.8125rem] font-semibold text-foreground md:text-xs">
          {f.textSources}
        </span>
        {#if isKeyMode}
          <span class="text-xs text-muted-foreground">
            {f.textSourcesSingleHint}
          </span>
        {/if}
      </div>
      <div class="ui-row-sm">
        {#each TEXT_SOURCES as src (src)}
          {const lag = $derived(lagMap.get(src) ?? null)}
          <button {...srcBtnA(src, effQs.text_sources.includes(src), lag)}>
            <span lang="en">{src}</span>
            {#if lag}
              <span class="ui-badge leading-tight" data-tone="warn" data-size="xs" lang="en">
                <Ic.TriangleAlert class="size-2.5 shrink-0" />{lag.version}
              </span>
            {/if}
          </button>
        {/each}
      </div>
    </div>
    {#if !isKeyMode}
      {#snippet refKindsSection()}
        <div class="ui-stack-sm">
          <span class="text-[0.8125rem] font-semibold text-foreground md:text-xs">
            {f.refKinds}
          </span>
          <div class="ui-row-sm">
            {#each REF_KINDS as kind (kind)}
              <button {...refBtnA(kind)}>{f.refKindLabels[kind]}</button>
            {/each}
          </div>
          {#if !liveRefsAllowed}
            <p class="text-xs text-muted-foreground">{f.disabledByScope}</p>
          {/if}
        </div>
      {/snippet}
      {#snippet firstSeenSection()}
        <div class="ui-stack-sm">
          <span class="text-[0.8125rem] font-semibold text-foreground md:text-xs">
            {f.firstSeen}
          </span>
          <div class="flex items-center gap-2">
            {@render UI.selectField(verSel("min", qs.first_seen_min))}
            <span class="shrink-0 text-muted-foreground" aria-hidden="true">—</span>
            {@render UI.selectField(verSel("max", qs.first_seen_max))}
          </div>
        </div>
      {/snippet}
      {#if lastSeenAllowed}
        {@render refKindsSection()}
        <div class="grid gap-4 md:grid-cols-2">
          {@render firstSeenSection()}
          <div class="ui-stack-sm">
            <span class="text-[0.8125rem] font-semibold text-foreground md:text-xs">
              {f.lastSeen}
            </span>
            <div class="flex items-center gap-2">
              {@render UI.selectField(lsSel("min", qs.last_seen_min))}
              <span class="shrink-0 text-muted-foreground" aria-hidden="true">—</span>
              {@render UI.selectField(lsSel("max", qs.last_seen_max))}
            </div>
          </div>
        </div>
      {:else}
        <div class="grid gap-4 md:grid-cols-2">
          {@render refKindsSection()}
          {@render firstSeenSection()}
        </div>
      {/if}
      <div class="grid gap-4 md:grid-cols-3">
        <AutocompleteInput {...spkAc} {...dlgAc} fetchItems={spkFetch} {...spk1} {...spk2} />
        <AutocompleteInput {...colAc} {...dlgAc} fetchItems={colFetch} {...col1} {...col2} />
        <AutocompleteInput {...exAc} {...exOpt} {...exFn} />
      </div>
    {/if}
  </div>
{/snippet}
{#snippet scopeControl()}
  <div
    role="group"
    aria-label={s.scopeLabel}
    data-seg-size="md"
    class="ui-seg h-auto min-h-8 w-full items-stretch sm:w-auto"
  >
    {#if isVersionScope}
      <div class={SCOPE_SEL_WRAP}>
        <span aria-hidden="true" class="pointer-events-none inline-flex items-center gap-1">
          <span>{activeVersionLabel}</span>
          <Ic.ChevronDown class="size-3.5 shrink-0 opacity-85" />
        </span>
        <select
          id="filter-scope"
          value={scopeSelectVal}
          aria-label={s.scopeVersionPickerAria}
          onchange={(e) => onScopeSelect(e.currentTarget.value)}
          class="absolute inset-0 size-full cursor-pointer text-base opacity-0 outline-none"
        >
          {#each scopeVersionOpts as opt (opt.value)}
            <option value={opt.value} disabled={opt.disabled} lang={opt.lang}>{opt.label}</option>
          {/each}
        </select>
      </div>
    {:else}
      <button
        {...BTN}
        aria-pressed={false}
        onclick={() => onScope("latest")}
        class={cn(SCOPE_ITEM, SCOPE_OFF)}
      >
        {latestCompactLabel}
      </button>
    {/if}
    <button
      {...BTN}
      aria-pressed={qs.scope === "all"}
      onclick={() => onScope("all")}
      class={cn(SCOPE_ITEM, qs.scope === "all" ? SCOPE_ON : SCOPE_OFF)}
    >
      {s.scopes.all}
    </button>
    <button
      {...BTN}
      aria-pressed={qs.scope === "removed"}
      onclick={() => onScope("removed")}
      class={cn(SCOPE_ITEM, qs.scope === "removed" ? SCOPE_ON : SCOPE_OFF)}
    >
      {s.scopes.removed}
    </button>
  </div>
{/snippet}
{#snippet filterBar()}
  <div class="flex flex-col gap-2.5 border-t border-border-subtle pt-2.5 sm:pt-3">
    <div class="flex flex-wrap items-center justify-between gap-2 sm:justify-start">
      {@render UI.localeSwitcher(qs.locale, onLoc, undefined, {
        secondary: {
          active: qs.secondary_locale !== null,
          onToggle: onSecTog,
          loading: pendingSecondary,
        },
      })}
      <div class="order-3 w-full sm:order-none sm:w-auto">
        {#if isCl}
          <UI.SegmentedToggle
            {...clSegA}
            ariaLabel={cm.filters}
            size="md"
            class="w-full sm:w-auto"
            buttonClass="flex-1 sm:flex-none"
          />
        {:else}
          {@render scopeControl()}
        {/if}
      </div>
      <button
        {...trayA}
        data-variant={trayV}
        onclick={togTray}
        class="ui-btn order-2 sm:order-none sm:ml-auto"
      >
        <Ic.SlidersHorizontal class="size-3.5" />{trayLbl}
      </button>
    </div>
    {#if trayOpen}{@render filterTray()}{/if}
    {#if activeCount > 0}
      <div class="ui-row-sm">
        {#each activeChips as [id, prefix, value, clear, lang] (id)}
          {const rmLbl = $derived(fmt(f.chipRemove, { label: `${prefix}${colonSep}${value}` }))}
          <button {...BTN} aria-label={rmLbl} onclick={() => fPatch(clear)} class={CHIP_RM}>
            <span>{prefix}{colonSep}<span {lang}>{value}</span></span><Ic.X class="size-3" />
          </button>
        {/each}
        <button {...GHOST_B} data-size="xs" onclick={() => fPatch(CLEAR)} class="ui-btn">
          {cm.clearFilters}
        </button>
      </div>
    {/if}
  </div>
{/snippet}
{#snippet hitLifecycleBadges(hit: Hit)}
  {#if isCl}
    {@render UI.changeBadge(hit.change?.kind)}
    {@render UI.firstSeenBadge(hit.value_first_seen)}
  {:else if qs.scope !== "latest" && !isLiveInChannel(hit)}
    {#if hit.value_last_seen}
      {const span = $derived(
        hit.value_first_seen === hit.value_last_seen
          ? hit.value_first_seen
          : `${hit.value_first_seen}–${hit.value_last_seen}`,
      )}
      <span
        class="ui-badge font-mono"
        data-tone="del"
        data-size="md"
        title={fmt(r.retiredSpanTooltip, {
          first: hit.value_first_seen,
          last: hit.value_last_seen,
          channel: chName,
        })}
      >
        {fmt(r.retiredSpanBadge, { span })}
      </span>
    {:else}
      {@render UI.changeBadge("removed")}
      {@render UI.firstSeenBadge(hit.value_first_seen)}
    {/if}
  {:else}
    {@render UI.firstSeenBadge(hit.value_first_seen)}
  {/if}
{/snippet}
{#snippet refChip(chip: RefChip, priLang: string)}
  {const ChipIcon = $derived(chip.kind === "excel" ? Ic.Table2 : Ic.MessagesSquare)}
  <UI.AppLink href={chip.href} prefetch={chip.kind === "excel"} class={CHIP_LINK}>
    <ChipIcon class="mt-0.5 size-3 shrink-0 transition-colors group-hover:text-primary" />
    {#if chip.kind === "excel"}
      <span class="inline-flex min-w-0 flex-1 flex-wrap items-baseline gap-x-1 gap-y-0.5">
        <span lang="en" class={EX_LBL}>{@render UI.camelWbr(chip.label)}</span>
        {#if chip.matchCount > 1}<span lang="en" class={CHIP_CNT}>×{chip.matchCount}</span>{/if}
      </span>
    {:else}
      <span
        class="flex min-w-0 flex-1 flex-col gap-0.5 sm:inline-flex sm:flex-row sm:flex-wrap sm:items-center sm:gap-x-1 sm:gap-y-0.5"
      >
        {#if chip.speaker}
          {const sp = $derived(chip.speaker)}
          <span class={SPK_WRAP} title={chip.speakerTooltip}>
            {#if sp.rolePrefix !== null}
              <span lang={priLang} class="break-words">{sp.rolePrefix}</span>
              <span class="shrink-0" aria-hidden="true">→</span>
            {/if}
            <span lang={priLang} class="font-medium break-words text-foreground">
              {sp.displayName}
            </span>
            {#if sp.title !== null}<span lang={priLang} class={CHIP_TTL}>{sp.title}</span>{/if}
          </span>
          <span class="hidden shrink-0 text-border sm:inline" aria-hidden="true">|</span>
        {/if}
        <span lang={chip.isUi ? undefined : priLang} class="min-w-0 break-words">
          {chip.container}
        </span>
      </span>
    {/if}
    <Ic.ArrowUpRight class={ARR_ICO} />
  </UI.AppLink>
{/snippet}
{#snippet keyRow(
  hit: Hit,
  k: HKey,
  dupes: StrSet,
  scope: string,
  altSec?: Alt,
  dm: Dm = "diff",
  deferred = false,
)}
  {const ki = $derived(keyInfo(hit, k, dupes, scope, altSec, dm))}
  <li class={cn("ui-panel-subtle flex flex-col gap-1.5 px-3 py-2", deferred && "deferred-row")}>
    <div class="flex flex-nowrap items-start justify-between gap-2">
      <div
        class="flex min-w-0 flex-1 flex-col gap-0.5 sm:flex-row sm:flex-wrap sm:items-center sm:gap-x-2 sm:gap-y-1"
      >
        <div class="flex min-w-0 items-center gap-1.5">
          <code lang="en" class={KEY_C}>{k.text_key}</code>
          {@render UI.copyBtn(BT.copyProps(cb, `key:${ki.expKey}`, k.text_key, r.copyKey))}
          {#if !isCl && qs.scope !== "latest" && isLiveInChannel(hit) && !isLiveInChannel(k)}
            {@render UI.changeBadge("removed", "px-1.5")}
          {/if}
        </div>
        {#if shouldShowKeyVersionSpan(k, hit.value_first_seen, qs.channel)}
          <span class="ui-meta" title={fmt(r.keySpanTooltip, { version: k.pair_first_seen })}>
            {fmt(r.keySpan, { spans: k.version_spans })}
          </span>
        {/if}
      </div>
      <div class="shrink-0">
        {@render UI.historyBtn(() => openHistory(hit, k.text_key))}
      </div>
    </div>
    {#if altSec && ki.secLoc}
      <div class={ALT_BOX}>
        <div class="flex items-start justify-between gap-2">
          <div class="min-w-0 flex-1">
            <span class={ALT_LBL}>
              {fmt(r.altSecondaryLabel, { locale: ki.secLoc })}
              {@render UI.changeBadge(altSec.change?.kind, "px-1.5 font-sans")}
            </span>
            {#if !ki.showAltDiff}
              <span lang={secLang}>
                <AnnotatedText text={altSec.text} rubies={altSec.rubies} class="text-foreground" />
              </span>
            {/if}
          </div>
          {@render UI.copyBtn(BT.localeCopy(cb, `alt:${ki.expKey}`, ki.secLoc, altSec.text))}
        </div>
        {#if ki.showAltDiff && ki.altDiff}<DiffView {...ki.altDiff} />{/if}
      </div>
    {/if}
    {#if ki.chips.length}
      <div class="ui-row-sm">
        {#each ki.exp ? ki.chips : ki.chips.slice(0, 3) as chip (chip.id)}
          {@render refChip(chip, ki.priLang)}
        {/each}
        {#if ki.chips.length > 3}
          <button {...BTN} aria-expanded={ki.exp} onclick={togRef(ki.expKey)} class={CHIP_MORE}>
            {ki.exp ? cm.showFewer : fmt(cm.moreItems, { count: ki.chips.length - 3 })}
          </button>
        {/if}
      </div>
    {/if}
  </li>
{/snippet}
{#snippet hitCard(hit: Hit, hitKey: string, deferred: boolean)}
  {const hi = $derived(hitInfo(hit, hitKey))}
  <article class={cn("ui-panel p-3.5 sm:p-4", deferred && "deferred-card")}>
    <header class="flex flex-nowrap items-start justify-between gap-2">
      <div class="ui-row min-w-0 flex-1">
        <span class="ui-badge font-mono" data-tone="sec" data-size="md" lang="en">
          {hit.text_source}
        </span>
        {#if hi.title || (hi.secTitle && hi.secTitle !== hi.title)}
          <span
            class="order-last flex min-w-0 basis-full flex-col gap-0.5 sm:order-none sm:inline-flex sm:basis-auto sm:flex-row sm:items-center sm:gap-1.5"
          >
            {#if hi.title}
              <span lang={hi.lang} title={hi.title} class={TTL_PRI}>
                {hi.title}
              </span>
            {/if}
            {#if hi.secTitle && hi.secTitle !== hi.title}
              {#if hi.title}
                <span class="hidden text-border sm:inline" aria-hidden="true">/</span>
              {/if}
              <span lang={secLang} title={hi.secTitle} class={TTL_SEC}>{hi.secTitle}</span>
            {/if}
          </span>
        {/if}
        {@render hitLifecycleBadges(hit)}
      </div>
      {#if hi.anyD || !qs.secondary_locale}
        <div class="flex shrink-0 items-center gap-1.5">
          {#if hi.anyD}{@render UI.diffToggle(hi.mode, setHitMode(hitKey))}{/if}
          {#if !qs.secondary_locale}{@render UI.copyBtn(priCopy(hit, hitKey))}{/if}
        </div>
      {/if}
    </header>
    <div>
      {#if hi.mainD && hi.mode === "diff"}
        {#if !qs.secondary_locale}
          <DiffView {...hi.d1} {...hi.d2} />
        {:else}
          <BilingualText
            {...hi.b1}
            {...hi.b2}
            {...hi.b3}
            {...hi.bDiff}
            primaryDiff={hi.d1.blocks}
          />
        {/if}
      {:else}
        <BilingualText {...hi.b1} {...hi.b2} {...hi.b3} />
      {/if}
    </div>
    {#if hit.keys.length}
      <div class="ui-stack-sm border-t border-border-subtle pt-3">
        {#if hit.total_key_count > 1}
          <div class="ui-meta">
            {fmt(r.keysCount, { shown: num(hit.keys.length), total: num(hit.total_key_count) })}
          </div>
        {/if}
        <ul class="ui-stack-sm">
          {#each hit.keys as k (k.text_key)}
            {const alt = $derived(hi.sec.differingByKey.get(k.text_key))}
            {@render keyRow(hit, k, hi.dupes, `c:${hitKey}`, alt, hi.mode)}
          {/each}
        </ul>
        {#if hi.rem > 0}
          <div>
            <button {...BTN} onclick={() => (keysHit = hit)} class={BROWSE_B}>
              {fmt(r.browseKeys, { remaining: num(hi.rem) })}
            </button>
          </div>
        {/if}
      </div>
    {/if}
  </article>
{/snippet}
{#snippet pageRangeEmpty(title: string, message: string, lastPage: number, isAlert: boolean)}
  {#snippet body()}
    {#if isAlert}
      <Ic.CircleX class="order-first size-6 text-diff-del-foreground" />
    {:else}
      <SearchX class={EM_ICO} />
    {/if}
    <div class="ui-row justify-center">
      {#each pageBtns(lastPage) as [pg, lbl, isLast] (pg)}
        {const v = $derived(isLast || lastPage <= 1 ? "primary" : undefined)}
        <UI.AppLink
          href={buildPageUrl(pg)}
          prefetch
          data-variant={v}
          class={isLast ? PAGE_LAST : PAGE_BTN}
        >
          {lbl}
        </UI.AppLink>
      {/each}
    </div>
  {/snippet}
  {@render UI.emptyState({ role: isAlert ? "alert" : undefined, title, message, children: body })}
{/snippet}
{#snippet keysDrawer()}
  <UI.DrawerDialog {...drwA} ariaLabelledBy="doc-keys-drawer-title" class="sm:max-w-2xl">
    {@render UI.copyLive(cb)}
    <div
      class="ui-drawer-hdr gap-2 pt-[calc(0.75rem+env(safe-area-inset-top,0px))] pr-[calc(1rem+env(safe-area-inset-right,0px))] pb-3 pl-[calc(1rem+env(safe-area-inset-left,0px))] sm:gap-3 sm:pt-[calc(1rem+env(safe-area-inset-top,0px))] sm:pr-[calc(1.25rem+env(safe-area-inset-right,0px))] sm:pb-4 sm:pl-[calc(1.25rem+env(safe-area-inset-left,0px))]"
    >
      <div class="ui-stack-xs min-w-0 flex-1 sm:gap-1.5">
        <h2
          id="doc-keys-drawer-title"
          tabindex="-1"
          class="text-sm font-semibold tracking-tight outline-none sm:text-base"
        >
          {kd.title}
        </h2>
        {#if keysHit && drawerInfo}
          {const d = $derived(drawerInfo)}
          <div class="ui-row-sm gap-1 sm:gap-1.5">
            {@render UI.sourceBadges(keysHit.text_source, keysHit.locale, qs.channel)}
            {@render hitLifecycleBadges(keysHit)}
          </div>
          {#if d.dTitle}<p lang={d.dLang} title={d.dTitle} class={DRW_TTL}>{d.dTitle}</p>{/if}
          {#if d.dPreview}<p lang={d.dLang} class={DRW_PREV}>{d.dPreview}</p>{/if}
          <span class="ui-meta pt-0.5">{d.countText}</span>
        {/if}
      </div>
      {@render UI.drawerCloseBtn(cm.close)}
    </div>
    <div {@attach syncKeysDrawer} class="ui-drawer-body">
      {#if keysHit && drawerInfo}
        {const d = $derived(drawerInfo)}
        <div class="flex flex-col gap-3">
          <ul class="ui-stack-sm">
            {#each drawerKeys as k, idx (k.text_key)}
              {@render keyRow(keysHit, k, drawerDupes, d.scope, undefined, "diff", deferKey(idx))}
            {/each}
          </ul>
          {#if activeLoaded?.status === "error"}
            {@render UI.errorAlert(errKeys, { compact: true, onRetry: moreKeys })}
          {:else if keysInitLoading}
            <div class="flex items-center gap-2 py-2 text-xs text-muted-foreground">
              <Ic.LoaderCircle class="size-3.5 animate-spin" />{cm.loading}
            </div>
          {:else if canLoadMoreKeys}
            <div>
              <button {...BTN} disabled={keysLoading} onclick={moreKeys} class={MORE_BTN}>
                {#if keysLoading}
                  <Ic.LoaderCircle class="size-3.5 animate-spin" />{cm.loading}
                {:else}
                  {loadMoreLabel}
                {/if}
              </button>
            </div>
          {:else if d.capNotice}
            <p class="ui-panel-subtle px-3.5 py-2.5 text-xs leading-relaxed text-muted-foreground">
              {d.capNotice}
            </p>
          {/if}
        </div>
      {/if}
    </div>
  </UI.DrawerDialog>
{/snippet}
{#snippet keyIcon()}<Ic.Hash class={EM_ICO} />{/snippet}
{#snippet emptyIcon()}<SearchX class={EM_ICO} />{/snippet}
{#snippet loadingIcon()}
  <Ic.LoaderCircle class="order-first size-5 animate-spin text-muted-foreground" />
{/snippet}

<div class="ui-stack gap-3 sm:gap-4" aria-busy={modeLoading || pendingSecondary || undefined}>
  {@render UI.copyLive(cb)}
  <span class="sr-only" role="status" aria-live="polite">{modeLoading ? cm.loading : ""}</span>
  <section class="ui-panel relative gap-2.5 p-3 sm:gap-3 sm:p-4">
    {#if modeLoading}
      <div
        aria-hidden="true"
        class="pointer-events-none absolute inset-x-3 top-0 h-0.5 overflow-hidden rounded-full bg-primary/15"
      >
        <div class="h-full w-full animate-pulse bg-primary"></div>
      </div>
    {/if}
    <div class="ui-between">
      <UI.SegmentedToggle
        {...modeSegA}
        ariaLabel={cm.viewsAria}
        size="md"
        buttonClass="px-2.5 sm:px-3"
      />
      {@render helpPopover()}
    </div>
    {@render searchForm()}
    {@render filterBar()}
  </section>
  {#if capOver && maxPages !== null && capMsg}
    {@render pageRangeEmpty(capMsg[0], capMsg[1], maxPages, true)}
  {:else if effError !== null}
    {@render UI.errorAlert(effError, { class: "rounded-xl px-4 py-3" })}
  {/if}
  {#if showKeyPrompt}
    {@render UI.emptyState({
      message: fmt(s.keyEmptyPrompt, { locale: qs.locale }),
      children: keyIcon,
    })}
  {:else if showModeLoading}
    {@render UI.emptyState({
      role: "status",
      message: cm.loading,
      class: "min-h-[40dvh]",
      children: loadingIcon,
    })}
  {:else if response !== null}
    <div class={cn("ui-stack gap-3 transition-opacity sm:gap-4", modeLoading && "opacity-60")}>
      <div class="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
        <span class="ui-meta">{summaryText}</span>
        {#if !isKeyMode}
          <div class="ui-row-sm ml-auto">
            <div class="inline-flex items-center gap-1.5">
              <label for="filter-sort" class="ui-kicker shrink-0">{cm.sortLabel}</label>
              {@render UI.selectField({ ...sortSel, onchange: onSort })}
            </div>
            {#if isSm.current && total > 0}
              {@render pageSizeToggle([25, 50, 100], limit, (l) => patch({ limit: l }))}
            {/if}
          </div>
        {/if}
      </div>
      {#if !shownHits.length}
        {#if !isKeyMode && total > 0 && page > 1}
          {@render pageRangeEmpty(oorMsg[0], oorMsg[1], matchedPages, false)}
        {:else}
          {@render UI.emptyState({
            title: cm.emptyTitle,
            message: r.emptyHint,
            actionLabel: activeCount > 0 ? cm.clearFilters : undefined,
            onAction: () => patch(CLEAR),
            children: emptyIcon,
          })}
        {/if}
      {:else}
        <div class="flex flex-col gap-3">
          {#each shownHits as hit, idx (`${keyPfx}:${hitUid(hit)}`)}
            {@render hitCard(hit, hitUid(hit), idx >= 8)}
          {/each}
        </div>
        {#if !isKeyMode && total > 0}
          <PaginationBar {page} {total} {limit} maxOffset={p.maxSearchOffset} {buildPageUrl} />
          {#if !isSm.current}
            <div class="flex justify-center sm:hidden">
              {@render pageSizeToggle([25, 50, 100], limit, (l) => patch({ limit: l }))}
            </div>
          {/if}
        {/if}
      {/if}
    </div>
  {/if}
</div>
{@render keysDrawer()}
{#if KeyHistoryDrawerComp}
  <KeyHistoryDrawerComp {...khA} stacked={keysHit !== null} onClose={closeHist} />
{/if}
