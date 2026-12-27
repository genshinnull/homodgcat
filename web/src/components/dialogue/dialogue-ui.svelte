<script lang="ts" module>
  import PanelRightClose from "@lucide/svelte/icons/panel-right-close";
  import type { Component } from "svelte";

  import { AppLink, copyBtn, SegmentedToggle, type SegmentedOption } from "@/components/shared";
  import * as Ic from "@/components/shared/icons.ts";
  import type { SpeakerLineCount } from "@/generated/types";
  import { formatVoiceCueLabel } from "@/lib/dialogue-script.ts";
  import * as dlgUrl from "@/lib/dialogue-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import * as su from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  type Loc = su.Locale;
  type Ch = su.Channel;
  type SList = readonly SpeakerLineCount[];
  type Seg = readonly SegmentedOption<string>[];
  type Params = Record<string, string | number | null | undefined>;
  type CueBase = { voice_dir: string; voice_token: string; sample_file?: string | null };
  type Cue = CueBase & { voiced_line_count: number; sample_file?: string };
  type CueOpts = { showIcon?: boolean; compact?: boolean; pool?: boolean; class?: string };
  type RedOpts = { compact?: boolean; voicedTone?: "primary" | "neutral"; voicedTitle?: string };
  type SerOpts = { title?: string | null; compact?: boolean; class?: string };
  type SpeakerVarOpts = {
    boxed?: boolean;
    class?: string;
    maxItems?: number;
    query?: string;
    expanded?: boolean;
    hideOverflowLabel?: boolean;
    onToggleExpand?: () => void;
  };
  type Act = { readonly activity_id: number; readonly title?: string | null };
  type LineAct = {
    copiedId: string | null;
    copyLineId: string;
    copyLinkId: string;
    onCopyLine: () => void;
    onCopyPermalink: () => void;
    onOpenHistory: () => void;
    mode?: "inline" | "choice" | "floating";
    hasVoiceButton?: boolean;
    class?: string;
  };
  export type IconComp = Component<{ class?: string; "aria-hidden"?: "true" | boolean }>;
  const ACT_CLS =
    "archival-pill gap-1.5 border-border px-2.5 py-0.5 text-xs font-medium text-foreground";
  const SV_W = "flex flex-wrap text-muted-foreground";
  const SV_B = "rounded border border-border-subtle px-1.5 py-px";
  export const DEPTH_MARGIN = ["", "", "ml-3", "ml-6", "ml-9"] as const;
  export const localeToHtmlLang = (l: Loc): "zh-Hans" | "en" => (l === "CHS" ? "zh-Hans" : "en");
  export const formatTitleVariant = (n: string, l: Loc) => (l === "CHS" ? `「${n}」` : `(${n})`);
  export const buildChapterLabel = (a?: string | null, b?: string | null) =>
    [a, b].filter(Boolean).join(" ");
  export const matchesVoiceCueQuery = (c: CueBase, q: string) => {
    const s = q.trim().toLowerCase();
    const xs = [formatVoiceCueLabel(c), c.voice_dir, c.voice_token, c.sample_file ?? ""];
    return !s || xs.some((x) => x.toLowerCase().includes(s));
  };
  const cueQ = (locale: Loc, channel: Ch, cue: string, pool?: boolean) =>
    pool ? { channel, locale, cue: null, view: "redacted" as const } : { channel, locale, cue };
  export async function fetchJsonItems<R>(path: string, p: Params, sha: string, sig: AbortSignal) {
    const u = su.buildHelperUrl(path, p, sha);
    const r = await fetch(u, { signal: sig, headers: { Accept: "application/json" } });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    return ((await r.json()) as { items: readonly R[] }).items;
  }
  export const countSpeakerVariants = (ov?: SList, ti?: SList): number =>
    (ov?.length ?? 0) + (ti?.length ?? 0);
  export { activityPills, cueChip, lineActions, panelCloseBtn, redactedBadges };
  export { seriesPill, speakerVariants, tagPill, voiceCueChip, voicedCount, voiceLangToggle };
</script>

{#snippet panelCloseBtn(isDrawer: boolean, onclick: () => void, cls?: string)}
  {const l = i18n.t.dialogue.reader.navPanelClose}
  {const Icon = isDrawer ? Ic.X : PanelRightClose}
  {const c = cn("ui-icon-btn", cls)}
  <button type="button" {onclick} aria-label={l} title={l} data-variant="ghost" class={c}>
    <Icon class="size-4" />
  </button>
{/snippet}
{#snippet voiceLangToggle(options: Seg, val: string | null, onSelect: (l: string) => void)}
  {const al = i18n.t.dialogue.voice.languageGroupLabel}
  <SegmentedToggle {options} value={val ?? ""} {onSelect} ariaLabel={al} size="xs" allowReselect />
{/snippet}
{#snippet voicedCount(count: number, title?: string, cls?: string, iconCls?: string)}
  {const vt = i18n.t.dialogue.voice}
  {const c = cn("ui-meta inline-flex items-center gap-1", cls)}
  <span title={title ?? vt.scriptedTooltip} class={c}>
    <Ic.Volume2 class={iconCls ?? "size-3 shrink-0 opacity-80"} />
    <span>{i18n.num(count)}</span><span class="sr-only">{vt.voicedLinesSr}</span>
  </span>
{/snippet}
{#snippet voiceCueChip(href: string, label: string, count: number, title?: string, o?: CueOpts)}
  {const show = o?.showIcon ?? true}
  {const sc = cn("text-muted-foreground tabular-nums", !o?.compact && "text-[10px]")}
  <AppLink
    {href}
    {title}
    data-tone="primary"
    class={cn("ui-chip", o?.compact && "text-[10px]", o?.class)}
  >
    {#if show}<Ic.Volume2 class="size-2.5 shrink-0 text-primary" />{/if}
    <span lang="en">{label}</span><span class={sc}>{i18n.num(count)}</span>
  </AppLink>
{/snippet}
{#snippet cueChip(cue: Cue, cid: string, locale: Loc, channel: Ch, o?: CueOpts)}
  {const l = formatVoiceCueLabel(cue)}
  {const u = dlgUrl.buildDialogueCollectionUrl(cid, cueQ(locale, channel, l, o?.pool))}
  {@render voiceCueChip(u, l, cue.voiced_line_count, cue.sample_file, o)}
{/snippet}
{#snippet speakerVariants(l: Loc, ov?: SList, ti?: SList, o?: SpeakerVarOpts)}
  {const all = [
    ...(ov ?? []).map((v) => [`o:${v.name}`, `→ ${v.name}`, v.line_count, false, v.name] as const),
    ...(ti ?? []).map(
      (v) => [`t:${v.name}`, formatTitleVariant(v.name, l), v.line_count, true, v.name] as const,
    ),
  ]}
  {#if all.length > 0}
    {const boxed = Boolean(o?.boxed)}
    {const q = (o?.query ?? "").trim().toLowerCase()}
    {const ordered = q
      ? [
          ...all.filter((v) => v[4].toLowerCase().includes(q)),
          ...all.filter((v) => !v[4].toLowerCase().includes(q)),
        ]
      : all}
    {const cap = o?.maxItems}
    {const isExp = Boolean(o?.expanded)}
    {const items = cap && !isExp && ordered.length > cap ? ordered.slice(0, cap) : ordered}
    {const hidden = ordered.length - items.length}
    {const sz = boxed ? "items-center gap-1.5 text-[11px]" : "gap-x-1.5 gap-y-0.5 text-[10px]"}
    <div lang={localeToHtmlLang(l)} class={cn(SV_W, sz, o?.class)}>
      {#each items as [k, txt, cnt, isT] (k)}
        {const c = boxed
          ? cn(SV_B, isT ? "bg-card" : "bg-surface-subtle")
          : cn("break-words", isT && "opacity-80")}
        <span class={c}>
          {txt}{#if boxed}<span class="font-mono opacity-75">({cnt})</span>{/if}
        </span>
      {/each}
      {#if o?.onToggleExpand && cap && ordered.length > cap}
        <button
          type="button"
          aria-expanded={isExp}
          onclick={o.onToggleExpand}
          class={boxed
            ? "archival-pill ui-hit-expand bg-card font-medium text-primary hover:bg-accent hover:text-accent-foreground"
            : "ui-hit-expand font-medium text-primary hover:underline"}
        >
          {isExp ? i18n.t.common.showFewer : i18n.count(i18n.t.common.moreItems, hidden)}
        </button>
      {:else if !o?.onToggleExpand && !o?.hideOverflowLabel && hidden > 0}
        <span class="font-mono text-muted-foreground/80">
          {i18n.count(i18n.t.common.moreItems, hidden)}
        </span>
      {/if}
    </div>
  {/if}
{/snippet}
{#snippet lineActions(o: LineAct)}
  {const rt = i18n.t.dialogue.reader}
  {const l = i18n.t.search.results.historyButton}
  {const c = i18n.t.common.copied}
  {const off = o.hasVoiceButton ? "" : undefined}
  {const cls = cn("ui-line-actions", o.class)}
  <div data-mode={o.mode ?? "inline"} data-voice-offset={off} class={cls}>
    {#each [["copy", o.copyLineId, o.onCopyLine, rt.copyLine], ["link", o.copyLinkId, o.onCopyPermalink, rt.copyPermalink]] as const as [icon, id, onclick, label] (icon)}
      {@render copyBtn({ icon, copied: o.copiedId === id, onclick, label, copiedLabel: c })}
    {/each}
    <button type="button" onclick={o.onOpenHistory} aria-label={l} title={l} class="ui-icon-btn">
      <Ic.Clock class="size-3" />
    </button>
  </div>
{/snippet}
{#snippet redactedBadges(redacted?: number | null, voiced?: number | null, o?: RedOpts)}
  {const ic = o?.compact ? "size-2.5" : "size-3"}
  {const neut = o?.voicedTone === "neutral"}
  {#if (redacted ?? 0) > 0}
    <span class="ui-badge" data-tone="warn">
      <Ic.EyeOff class={cn("shrink-0", ic)} />
      <span>{i18n.count(i18n.t.common.redactedLines, redacted!)}</span>
    </span>
  {/if}
  {#if (voiced ?? 0) > 0}
    {const vc = cn("ui-badge", neut && "font-mono text-foreground")}
    <span class={vc} data-tone={o?.voicedTone ?? "primary"} title={o?.voicedTitle}>
      <Ic.Volume2 class={cn("shrink-0", ic, neut && "text-primary")} />
      <span>{i18n.count(i18n.t.common.voicedLines, voiced!)}</span>
    </span>
  {/if}
{/snippet}
{#snippet tagPill(tag: string, l: Loc, ch: Ch, showCode = true, cls?: string)}
  <AppLink href={dlgUrl.buildDialogueTagUrl(tag, l, ch)} class={cn("archival-pill", cls)}>
    <Ic.Tag class="size-3 shrink-0" /><span>{dlgUrl.getQuestTagLabel(tag, i18n.t)}</span>
    {#if showCode}<span lang="en" class="hidden font-mono text-[10px] opacity-75 sm:inline">
        {tag}
      </span>{/if}
  </AppLink>
{/snippet}
{#snippet seriesPill(id: number, l: Loc, ch: Ch, o?: SerOpts)}
  {const cls = cn("archival-pill", !o?.title && "font-mono", o?.compact && "text-[10px]", o?.class)}
  <AppLink href={dlgUrl.buildDialogueSeriesUrl(id, l, ch)} class={cls}>
    <Ic.Layers class={cn("shrink-0", o?.compact ? "size-2.5" : "size-3")} />
    <span lang="en" class={o?.title ? "font-mono text-[10px]" : undefined}>series:{id}</span>
    {#if o?.title}<span lang={localeToHtmlLang(l)} class="max-w-44 truncate">{o.title}</span>{/if}
  </AppLink>
{/snippet}
{#snippet activityPills(acts: readonly Act[], l: Loc, ch: Ch, label?: string)}
  {#if acts.length > 0}
    {const sep = i18n.lang === "zh-Hans" ? "：" : ":"}
    <div class="ui-row pt-1 text-xs">
      {#if label}<span class="font-medium text-muted-foreground">{label}{sep}</span>{/if}
      {#each acts as a (a.activity_id)}
        {const u = dlgUrl.buildDialogueActivityUrl(a.activity_id, l, ch)}
        {const t =
          a.title || i18n.fmt(i18n.t.dialogue.browse.untitledActivity, { id: a.activity_id })}
        <AppLink href={u} class={ACT_CLS}>
          <Ic.Calendar class="size-3" />
          <span lang={a.title ? localeToHtmlLang(l) : undefined}>{t}</span>
        </AppLink>
      {/each}
    </div>
  {/if}
{/snippet}
