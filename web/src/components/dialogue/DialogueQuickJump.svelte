<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import type { Attachment } from "svelte/attachments";

  import { localeToHtmlLang, type IconComp } from "@/components/dialogue/dialogue-ui.svelte";
  import { DebouncedAbort, handleComboboxKeydown } from "@/components/shared/combobox.svelte.ts";
  import * as Ic from "@/components/shared/icons.ts";
  import type * as T from "@/generated/types";
  import * as df from "@/lib/dialogue-filter.ts";
  import { buildDialogueCollectionUrl, buildDialogueTagUrl } from "@/lib/dialogue-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import * as su from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  type GroupKey = "collection" | "tag" | "pool" | "speaker";
  type IC = IconComp;
  type Str = string | null;
  type CHit = T.CollectionAutocompleteResponse["items"][number];
  type SHit = T.SpeakerAutocompleteResponse["items"][number];
  type Opt = readonly [string, GroupKey, IC, string, string, Str?, boolean?, Str?, Str?];
  const COLL_IC: Record<string, IC> = {
    chapter: Ic.BookOpen,
    series: Ic.Layers,
    activity: Ic.Calendar,
  };
  const LISTBOX_ID = "dialogue-quick-jump-listbox";
  const OPT_PFX = "dialogue-quick-jump-opt-";
  const OPT_META =
    "flex min-w-0 items-center gap-1 pl-5.5 text-[11px] text-muted-foreground sm:inline-flex sm:max-w-[45%] sm:shrink-0 sm:pl-0";
  const KBD_C =
    "pointer-events-none absolute top-1/2 right-2 hidden -translate-y-1/2 items-center rounded border border-border bg-surface-subtle px-1.5 py-px font-mono text-[10px] font-medium text-muted-foreground sm:inline-flex";
  const GRP_H = "px-2.5 py-1 text-[11px] font-semibold tracking-wide text-muted-foreground";
  const GRP_SEP = "mt-1 border-t border-border-subtle pt-2";
  const ST_C = "flex items-center gap-2 px-3 py-2.5 text-xs text-muted-foreground";
  const INPUT_A = {
    type: "text",
    role: "combobox",
    "aria-autocomplete": "list",
    autocomplete: "off",
    autocorrect: "off",
    autocapitalize: "none",
    spellcheck: false,
    maxlength: df.MAX_AUTOCOMPLETE_QUERY_CHARS,
  } as const;
  const OPT_A = {
    type: "button",
    tabindex: -1,
    class:
      "ui-option min-h-11 flex-col items-stretch justify-center gap-0.5 rounded-lg py-2 sm:min-h-0 sm:flex-row sm:items-center sm:justify-between sm:gap-2",
  } as const;
  let p: {
    channel: su.Channel;
    locale: su.Locale;
    shortSha: string;
    compact?: boolean;
    enableSlashShortcut?: boolean;
    questTags?: readonly string[];
    class?: string;
  } = $props();
  const scope = $derived({ channel: p.channel, locale: p.locale });
  const scopeKey = $derived(`${p.channel}:${p.locale}`);
  let query = $derived.by(() => (void scopeKey, ""));
  let open = $derived.by(() => (void scopeKey, false));
  let loading = $derived.by(() => (void scopeKey, false));
  let options = $derived.by<readonly Opt[]>(() => (void scopeKey, []));
  let activeIndex = $derived.by(() => (void scopeKey, -1));
  let focused = $state(false);
  let inputEl = $state<HTMLInputElement | null>(null);
  let composing = false;
  const pending = new DebouncedAbort();
  const dt = $derived(i18n.t.dialogue);
  const lang = $derived(localeToHtmlLang(p.locale));
  const ph = $derived(p.compact ? dt.omniboxShortPlaceholder : dt.omniboxPlaceholder);
  const actId = $derived(open && options[activeIndex] ? `${OPT_PFX}${activeIndex}` : undefined);
  const showSlashHint = $derived(Boolean(p.enableSlashShortcut) && !query && !focused);
  const padR = $derived(query ? (p.compact ? "pr-8" : "pr-9") : showSlashHint && "sm:pr-8");
  const inCls = $derived(cn("ui-input", p.compact ? "pl-8" : "h-10 pl-9", padR));
  const sIc = $derived(cn("ui-input-icon", p.compact ? "left-2.5" : "left-3 size-4"));
  const groups = $derived(
    (
      [
        ["collection", dt.omniboxCollectionsGroup],
        ["tag", dt.omniboxTagsGroup],
        ["pool", dt.omniboxPoolsGroup],
        ["speaker", dt.omniboxSpeakersGroup],
      ] as const
    )
      .map(
        ([k, h]) =>
          [k, h, options.flatMap((o, i) => (o[1] === k ? [[o, i] as const] : []))] as const,
      )
      .filter((g) => g[2].length > 0),
  );
  const nb = (e: PointerEvent) => e.preventDefault();
  const closeMenu = () => (pending.cancel(), (open = loading = false), (activeIndex = -1));
  const clr = () => (closeMenu(), (query = ""), (options = []), inputEl?.focus());
  const cleanup: Attachment = () => (void scopeKey, () => (pending.cancel(), (composing = false)));
  const isEdit = (t: EventTarget | null) =>
    t instanceof HTMLElement &&
    (t.isContentEditable ||
      !!t.closest("[contenteditable=''], [contenteditable='true']") ||
      /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName));
  function onWinKey(e: KeyboardEvent) {
    if (!p.enableSlashShortcut || !inputEl || e.key !== "/" || e.isComposing) return;
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const doc = typeof document !== "undefined" ? document : null;
    if ([e.target, doc?.activeElement ?? null].some(isEdit) || doc?.querySelector("dialog[open]"))
      return;
    e.preventDefault();
    inputEl.focus();
    inputEl.select();
  }
  const mkPool = (a: string, b: string, c: string): Opt => [`pool-${a}`, "pool", Ic.Globe, b, c, a];
  const cu = (id: string) => buildDialogueCollectionUrl(id, scope);
  const locTags = (q: string): Opt[] =>
    df.matchQuickJumpTags(q, i18n.t, p.questTags ?? []).map(({ tag: t, label: l }) => {
      const u = buildDialogueTagUrl(t, p.locale, p.channel);
      return [`tag-${t}`, "tag", Ic.Tag, l, u, t];
    });
  const locPools = (q: string, ex: ReadonlySet<string>): Opt[] =>
    df
      .matchQuickJumpPools(q, i18n.t, ex)
      .map((x) => mkPool(x.collectionId, x.label, cu(x.collectionId)));
  function apply(xs: readonly Opt[]) {
    [options, activeIndex, loading] = [xs, xs.length ? 0 : -1, false];
  }
  function scheduleFetch(raw: string, delayMs = 180) {
    pending.cancel();
    const cleaned = raw.trim().slice(0, df.MAX_AUTOCOMPLETE_QUERY_CHARS);
    if (!cleaned) return (closeMenu(), (options = []));
    open = loading = true;
    activeIndex = -1;
    pending.schedule(async (signal) => {
      const get = async <R>(path: string, limit: number) => {
        const u = su.buildHelperUrl(path, { q: cleaned, ...scope, limit }, p.shortSha);
        const r = await fetch(u, { signal });
        return r.ok ? ((await r.json()) as { items: readonly R[] }).items : [];
      };
      try {
        const [cHits, sHits] = await Promise.all([
          get<CHit>("/_internal/autocomplete/collections", 8),
          get<SHit>("/_internal/autocomplete/speakers", 5),
        ]);
        if (signal.aborted) return;
        const [colls, pools, seen]: [Opt[], Opt[], string[]] = [[], [], []];
        for (const [i, hit] of cHits.entries()) {
          const m = df.mapCollectionHit(hit, i18n.t, scope);
          if (!m) continue;
          const { kind: k, targetId: id, label: l, href: u } = m;
          if (k === "pool") {
            if (!seen.includes(id)) {
              seen.push(id);
              pools.push(mkPool(id, l, u));
            }
          } else {
            const ic = COLL_IC[k] ?? Ic.MessagesSquare;
            const { metaCode: mc, labelIsData: ld, metaPrefix: mp, metaDataTitle: mt } = m;
            colls.push([`${k}-${id}-${i}`, "collection", ic, l, u, mc, ld, mp, mt]);
          }
        }
        const speakers: Opt[] = sHits.map((sp, i) => {
          const st = su.createDefaultSearchState({ ...scope, speaker_name: sp.name });
          const u = su.buildTextSearchUrl(st);
          const mc = df.formatSpeakerCountMeta(sp, i18n.t, i18n.num, true);
          return [`sp-${sp.name}-${i}`, "speaker", Ic.User, sp.name, u, mc, true];
        });
        const lp = locPools(cleaned, new Set(seen));
        apply([...colls, ...locTags(cleaned), ...pools, ...lp, ...speakers]);
      } catch {
        if (!signal.aborted) apply([...locTags(cleaned), ...locPools(cleaned, new Set())]);
      }
    }, delayMs);
  }
  const pick = (opt: Opt) => (closeMenu(), router.get(opt[4]));
  const onInput = (e: Event & { currentTarget: HTMLInputElement }) => {
    query = e.currentTarget.value;
    if (!composing && !(e instanceof InputEvent && e.isComposing)) scheduleFetch(query);
  };
  function onCompEnd(e: CompositionEvent & { currentTarget: HTMLInputElement }) {
    composing = false;
    scheduleFetch((query = e.currentTarget.value));
  }
  const onKey = (e: KeyboardEvent) =>
    handleComboboxKeydown(e, {
      composing,
      open,
      loading,
      count: options.length,
      activeIndex,
      canOpen: Boolean(query.trim()),
      onOpen: () => scheduleFetch(query, 0),
      onIndex: (i) => (activeIndex = i),
      onPick: (i) => options[i] && pick(options[i]),
      onClose: closeMenu,
    });
</script>

{#snippet optRow(opt: Opt, idx: number)}
  {const [, grp, Icon, label, , code, isData, pfx, dataT] = $derived(opt)}
  {const act = $derived(idx === activeIndex)}
  {const sp = $derived(grp === "speaker")}
  {const ic = $derived(cn("size-3.5 shrink-0", sp ? "text-muted-foreground" : "text-primary"))}
  <button
    {...OPT_A}
    id={`${OPT_PFX}${idx}`}
    role="option"
    aria-selected={act}
    data-active={act ? "" : undefined}
    onpointerdown={nb}
    onclick={() => pick(opt)}
    onpointerenter={() => (activeIndex = idx)}
  >
    <span class="flex min-w-0 items-center gap-2">
      <Icon class={ic} />
      <span lang={isData ? lang : undefined} class="min-w-0 flex-1 truncate font-medium">
        {label}
      </span>
      {#if sp}<Ic.ArrowUpRight class="size-3 shrink-0 text-muted-foreground sm:hidden" />{/if}
    </span>
    {#if pfx || dataT || code || sp}
      <span class={OPT_META}>
        {#if pfx}<span class="shrink-0">{pfx}</span>{/if}
        {#if pfx && dataT}<span aria-hidden="true" class="shrink-0">·</span>{/if}
        {#if dataT}<span {lang} class="min-w-0 truncate">{dataT}</span>{/if}
        {#if code}
          <span lang={sp ? undefined : "en"} class="min-w-0 truncate font-mono">
            {code}
          </span>
        {/if}
        {#if sp}<Ic.ArrowUpRight class="hidden size-3 shrink-0 sm:inline" />{/if}
      </span>
    {/if}
  </button>
{/snippet}
<svelte:window onkeydown={onWinKey} />
<div {@attach cleanup} class={cn("relative w-full", p.class)}>
  <div class="relative flex items-center">
    <Ic.Search class={sIc} />
    <input
      bind:this={inputEl}
      {...INPUT_A}
      aria-label={dt.omniboxPlaceholder}
      aria-expanded={open}
      aria-controls={open && !loading && options.length > 0 ? LISTBOX_ID : undefined}
      aria-activedescendant={actId}
      placeholder={ph}
      value={query}
      oninput={onInput}
      oncompositionstart={() => (composing = true)}
      oncompositionend={onCompEnd}
      onfocus={() => ((focused = true), query.trim() && scheduleFetch(query, 0))}
      onblur={() => ((focused = false), (composing = false), closeMenu())}
      onkeydown={onKey}
      class={inCls}
    />
    {#if query}
      {const cl = $derived(i18n.t.controls.clearInput)}
      {const cc = $derived(cn("ui-clear-btn", !p.compact && "right-2 size-6"))}
      <button type="button" aria-label={cl} title={cl} onpointerdown={nb} onclick={clr} class={cc}>
        <Ic.X class="size-3.5" />
      </button>
    {:else if showSlashHint}
      <kbd aria-hidden="true" class={KBD_C}>/</kbd>
    {/if}
  </div>
  {#if open}
    <div class="ui-popover-list mt-1.5 max-h-80 rounded-xl p-1.5 shadow-lg">
      {#if loading || !options.length}
        <div role="status" class={ST_C}>
          {#if loading}<Ic.LoaderCircle class="size-3.5 animate-spin" />{/if}
          {loading ? i18n.t.search.filters.loadingSuggestions : i18n.t.common.noMatches}
        </div>
      {:else}
        <div id={LISTBOX_ID} role="listbox" aria-label={dt.omniboxPlaceholder}>
          {#each groups as [k, heading, items], gIdx (k)}
            <div class={cn(GRP_H, gIdx > 0 && GRP_SEP)}>{heading}</div>
            {#each items as [opt, idx] (opt[0])}{@render optRow(opt, idx)}{/each}
          {/each}
        </div>
      {/if}
    </div>
  {/if}
</div>
