<script lang="ts">
  import { untrack } from "svelte";

  import * as dui from "@/components/dialogue/dialogue-ui.svelte";
  import VoiceRefsList, {
    type VoiceRefsSharedProps,
  } from "@/components/dialogue/VoiceRefsList.svelte";
  import * as Ic from "@/components/shared/icons.ts";
  import type * as T from "@/generated/types";
  import * as ds from "@/lib/dialogue-script.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Locale } from "@/lib/search-url.ts";
  import { cn } from "@/lib/utils.ts";

  type Talk = T.RedactedTalkView;
  type RLine = T.RedactedLineView;
  interface Props extends Omit<VoiceRefsSharedProps, "onCopyPath"> {
    talks: readonly Talk[];
    locale: Locale;
    secondaryLocale?: Locale | null;
    showTechIds: boolean;
    onCopyText: (id: string, value: string) => void;
    heading?: string;
    framed?: boolean;
    autoExpandLimit?: number;
    openTalkIds?: ReadonlySet<number>;
    onToggleTalk?: (talkId: number, isOpen: boolean) => void;
    hideHeaderExpandButton?: boolean;
    selectedVoiceCues?: ReadonlySet<string>;
    voiceCueColors?: ReadonlyMap<string, string>;
    highlightedRedactedKey?: string | null;
    onToggleVoiceCue?: (cueKey: string, domKey?: string) => void;
  }
  const MAX_CUES = 4;
  const DOT_C = "size-1.5 shrink-0 rounded-full bg-[var(--dot-color)]";
  const SUM_C =
    "ui-between cursor-pointer bg-warning/25 px-3.5 py-2.5 text-xs transition-colors select-none hover:bg-warning/40 focus-visible:-outline-offset-2";
  const CHEV_C = "details-disclosure-chevron size-3.5 shrink-0 text-warning-foreground";
  const EYE_C = "size-3.5 shrink-0 text-warning-foreground";
  const VC_C = "rounded-full border border-border-subtle bg-card px-2 py-px text-[11px]";
  const MC_WRAP =
    "inline-flex flex-wrap items-center gap-1 rounded-full border border-warning-border/80 bg-warning/40 px-2 py-px text-[10px] text-warning-foreground";
  const MC_ITEM =
    "rounded border border-warning-border/60 bg-card/85 px-1.5 py-px font-medium text-foreground";
  const CUE_BTN =
    "ui-toggle-chip h-auto bg-surface-subtle px-1.5 py-px font-mono text-[11px] font-medium";
  const CUE_SPAN = "ui-chip rounded-md border-border font-mono font-medium text-foreground";
  const BACK_C =
    "ui-chip border-border font-mono text-[10px] font-medium text-primary hover:border-primary/50 hover:bg-accent";
  const DET_C =
    "details-disclosure overflow-hidden rounded-xl border border-warning-border/70 bg-card/75";
  const FRAMED_C = "rounded-xl border border-dashed border-warning-border/75 bg-warning/15 p-3";
  const SC_ON = "border-primary/60 bg-accent font-semibold text-accent-foreground";
  const OV_C = "ui-badge bg-card/80 font-mono";
  const SEP_C = "font-normal text-muted-foreground";
  let p: Props = $props();
  let containerEl = $state<HTMLElement | null>(null);
  let highlightedKey = $state<string | null>(null);
  const rt = $derived(i18n.t.dialogue.redacted);
  const priLang = $derived(dui.localeToHtmlLang(p.locale));
  const secLang = $derived(p.secondaryLocale ? dui.localeToHtmlLang(p.secondaryLocale) : "en");
  const tidOf = (t: Talk) => t.redacted_talk_id;
  const n = (v: number) => i18n.num(v);
  const tLen = $derived(p.talks.length);
  const nLines = $derived(p.talks.reduce((a, t) => a + (t.line_count ?? t.lines?.length ?? 0), 0));
  const talksSig = $derived(p.talks.map(tidOf).join(","));
  const autoLimit = $derived(p.autoExpandLimit ?? ds.DEFAULT_REDACTED_AUTO_EXPAND_LIMIT);
  const initOpen = () =>
    p.talks.filter((t) => ds.shouldInitiallyExpandRedactedTalk(t, tLen, autoLimit)).map(tidOf);
  let localIds = $derived.by(() => (void talksSig, void autoLimit, untrack(initOpen)));
  const openIds = $derived(p.openTalkIds ?? new Set(localIds));
  const allExp = $derived(tLen > 0 && p.talks.every((t) => openIds.has(tidOf(t))));
  const sumTxt = $derived(i18n.fmt(rt.talksSummary, { talks: n(tLen), lines: n(nLines) }));
  const hdr = $derived(p.heading ?? rt.sectionHeading);
  const vr = $derived.by(() => {
    const {
      voiceConfig,
      voiceAudio,
      voicePlayer,
      copiedId,
      onCopyText: onCopyPath,
      locale,
      secondaryLocale,
    } = p;
    const variant = "inline" as const;
    return {
      voiceConfig,
      voiceAudio,
      voicePlayer,
      copiedId,
      onCopyPath,
      locale,
      secondaryLocale: secondaryLocale ?? null,
      variant,
    };
  });
  function onToggle(id: number, open: boolean) {
    if (p.onToggleTalk) return p.onToggleTalk(id, open);
    if (openIds.has(id) !== open)
      localIds = open ? [...localIds, id] : localIds.filter((x) => x !== id);
  }
  function togAll() {
    if (p.onToggleTalk) for (const t of p.talks) p.onToggleTalk(tidOf(t), !allExp);
    else localIds = allExp ? [] : p.talks.map(tidOf);
  }
  const sumCueCls = (k: string) =>
    cn(
      "archival-pill font-mono text-[10px] tabular-nums",
      p.selectedVoiceCues?.has(k) ? SC_ON : "bg-card/90 text-foreground",
    );
  const bkLbl = (node: number) => i18n.fmt(i18n.t.dialogue.reader.backEdgeJump, { node });
  const cueA = (sel: boolean, k: string, dk: string) => ({
    type: "button" as const,
    "aria-pressed": sel,
    "data-active": sel ? "accent" : undefined,
    onclick: () => p.onToggleVoiceCue?.(k, dk),
    class: CUE_BTN,
  });
  function talkInfo(t: Talk, ls: readonly RLine[]) {
    const [tid, h] = [t.redacted_talk_id, ls[0]?.dialog_node_id];
    const rng = h != null && ls.length > 1 ? `–#${ls.at(-1)!.dialog_node_id}` : "";
    const tl = t.talk_id != null ? `talk:${t.talk_id}` : `${t.source_kind} #${h ?? tid}${rng}`;
    const cues = ds.getRedactedTalkVoiceCues(t);
    const lc = i18n.count(i18n.t.common.redactedLines, t.line_count ?? ls.length);
    const mc = !cues.length && !t.has_unredacted_speakers ? ds.getRedactedMetadataCast(t) : null;
    const [vc, ex] = [t.voiced_line_count ?? 0, cues.length - MAX_CUES];
    return { tid, tl, cues, lc, vc, ex, mc, mcOv: mc?.overflowCount ?? 0 };
  }
  function lineInfo(talk: Talk, lines: readonly RLine[], line: RLine, idx: number) {
    const [tid, nid] = [talk.redacted_talk_id, line.dialog_node_id];
    const [sc, cols] = [p.selectedVoiceCues, p.voiceCueColors];
    const depth = Math.min(line.branch_depth ?? 0, 4);
    const cues = ds
      .extractNodeVoiceCues(line.voices)
      .map((c) => ({ ...c, col: cols?.get(c.key) ?? null, sel: !!sc?.has(c.key) }));
    const back = line.back_edge_ids ?? [];
    const fwd = (line.next_dialog_ids ?? []).filter((id) => !back.includes(id));
    const brIds = fwd.length > 1 || fwd[0] !== lines[idx + 1]?.dialog_node_id ? fwd : [];
    const targets = brIds.map((id) => `#${id}`).join(", ");
    const br = brIds.length ? i18n.fmt(rt.branchTargetsLabel, { targets }) : "";
    const dk = `redacted-${tid}-${nid}-${line.seq_idx}`;
    const hit = Boolean(sc?.size && cues.some((c) => c.sel));
    const accent = hit ? cues[0]?.col || "var(--primary)" : undefined;
    const isHl = highlightedKey === `${tid}:${nid}` || p.highlightedRedactedKey === dk;
    const cls = cn(
      "ui-scroll-target ui-stack-xs rounded-lg px-2.5 py-1.5 text-xs transition-colors",
      depth > 0 && "border-l-2 border-warning-border/65 pl-3",
      hit && !depth && "border-l-2 border-[var(--cue-accent)] bg-accent/25 pl-2.5",
      dui.DEPTH_MARGIN[depth],
      sc?.size && !hit && "opacity-45",
      isHl ? "bg-accent/45 ring-2 ring-primary/60" : "hover:bg-surface-subtle/65",
    );
    const [sp, ssp] = [line.speaker_name, line.secondary_speaker_name];
    const secOn = p.secondaryLocale != null && Boolean(ssp);
    const sDiff = secOn && ssp !== sp;
    const hasSpk = Boolean(talk.has_unredacted_speakers && (sp || secOn));
    const voices = ds.orderVoiceRefs(line.voices);
    const vp = { lineKey: dk, voices, copyIdPrefix: `redacted-voice:${dk}` };
    return { tid, vp, cues, back, br, dk, accent, cls, sp, ssp, sDiff, hasSpk };
  }
  async function jumpToNode(talkId: number, nodeId: number) {
    if (typeof document === "undefined") return;
    const sel = `[data-redacted-talk-id="${talkId}"][data-redacted-node-id="${nodeId}"]`;
    const el = (containerEl ?? document).querySelector<HTMLElement>(sel);
    if (!el) return;
    highlightedKey = `${talkId}:${nodeId}`;
    await ds.scrollElementIntoViewAsync(el, { behavior: "smooth", block: "center" });
    el.focus({ preventScroll: true });
  }
</script>

{#snippet cueLabel(label: string, color: string | null)}
  {#if color !== null}<span class={DOT_C} style:--dot-color={color} aria-hidden="true"></span>{/if}
  <code lang="en">{label}</code>
{/snippet}
{#snippet talkSummary(talk: Talk, lines: readonly RLine[])}
  {const s = $derived(talkInfo(talk, lines))}
  <summary class={SUM_C}>
    <span class="ui-row-sm min-w-0">
      <Ic.ChevronRight class={CHEV_C} />
      <Ic.EyeOff class={EYE_C} />
      <code lang="en" class="font-mono text-xs font-semibold text-foreground">{s.tl}</code>
      <span data-tone="warn" class="ui-badge">{s.lc}</span>
      {#if s.vc > 0}{@render dui.voicedCount(s.vc, undefined, VC_C)}{/if}
      {#if s.cues.length > 0}
        {#each s.cues.slice(0, MAX_CUES) as cue (`s-${s.tid}-${cue.key}`)}
          <span class={sumCueCls(cue.key)}>
            {@render cueLabel(cue.label, p.voiceCueColors?.get(cue.key) ?? null)}
            <span class="text-muted-foreground">×{n(cue.count)}</span>
          </span>
        {/each}
        {#if s.ex > 0}<span data-size="xs" class={OV_C}>+{n(s.ex)}</span>{/if}
      {:else if talk.has_unredacted_speakers}
        <span data-tone="outline" data-size="xs" class="ui-badge">{rt.speakersRecoveredBadge}</span>
      {:else if s.mc !== null}
        <span title={rt.metadataParticipantsTooltip} class={MC_WRAP}>
          <span class="font-medium">{rt.metadataParticipantsLabel}</span>
          {#each s.mc.visible as sp (`m-${s.tid}-${sp}`)}
            <span lang={priLang} class={MC_ITEM}>{sp}</span>
          {/each}
          {#if s.mcOv > 0}<span class="font-mono font-semibold">+{n(s.mcOv)}</span>{/if}
        </span>
      {/if}
    </span>
  </summary>
{/snippet}
{#snippet rLine(t: Talk, ls: readonly RLine[], l: RLine, i: number, help: boolean)}
  {const info = $derived(lineInfo(t, ls, l, i))}
  <li
    tabindex="-1"
    data-redacted-talk-id={String(info.tid)}
    data-redacted-node-id={String(l.dialog_node_id)}
    data-redacted-dom-key={info.dk}
    style:--cue-accent={info.accent}
    class={info.cls}
  >
    <div class="ui-row-sm">
      <code lang="en" class="archival-code tabular-nums">#{l.dialog_node_id}</code>
      {#each info.cues as c (`l-${info.dk}-${c.key}`)}
        {#if p.onToggleVoiceCue !== undefined}
          <button {...cueA(c.sel, c.key, info.dk)}>{@render cueLabel(c.label, c.col)}</button>
        {:else}
          <span class={CUE_SPAN}>{@render cueLabel(c.label, c.col)}</span>
        {/if}
      {/each}
      {#if info.hasSpk}
        <span class="ui-chip flex-wrap rounded-md border-border font-semibold text-foreground">
          {#if info.sp}<span lang={priLang}>{info.sp}</span>{/if}
          {#if info.sDiff}
            {#if info.sp}<span class={SEP_C} aria-hidden="true">/</span>{/if}
            <span lang={secLang} class="font-medium text-muted-foreground">{info.ssp}</span>
          {/if}
        </span>
      {/if}
      <span class="ui-italic-note">{rt.linePlaceholder}</span>
      {#if p.showTechIds || !help}
        <code lang="en" class="archival-code bg-card text-[10px]">{l.text_key}</code>
      {/if}
    </div>
    {#if info.vp.voices.length}
      <div class="pl-1"><VoiceRefsList {...vr} {...info.vp} /></div>
    {/if}
    {#if info.br || info.back.length > 0}
      <div class="ui-row-sm pl-1">
        {#if info.br}
          <span class="ui-chip font-mono text-[10px] text-muted-foreground">
            <Ic.CornerDownRight class="size-2.5 shrink-0" />{info.br}
          </span>
        {/if}
        {#each info.back as id (`b:${info.tid}:${l.dialog_node_id}:${id}`)}
          <button type="button" onclick={() => void jumpToNode(info.tid, id)} class={BACK_C}>
            <Ic.Undo2 class="size-2.5 shrink-0" />{bkLbl(id)}
          </button>
        {/each}
      </div>
    {/if}
  </li>
{/snippet}
{#if tLen > 0}
  <div bind:this={containerEl} class={cn("flex flex-col gap-2.5", p.framed && FRAMED_C)}>
    <div class={cn("ui-between", !p.framed && "border-b border-border-subtle pb-1.5")}>
      {#if p.framed}
        <div class="ui-row-sm min-w-0">
          <Ic.EyeOff class={EYE_C} />
          <h3 class="text-xs font-semibold text-warning-foreground">{hdr}</h3>
          <span data-tone="warn" class="ui-badge font-mono">{sumTxt}</span>
        </div>
      {:else if p.heading !== undefined}
        <h2 class="text-sm font-semibold text-foreground">{p.heading}</h2>
      {:else}
        <span class="ui-kicker tabular-nums">{sumTxt}</span>
      {/if}
      {#if !p.hideHeaderExpandButton}
        <button type="button" data-size="xs" aria-expanded={allExp} onclick={togAll} class="ui-btn">
          {allExp ? rt.collapseAll : rt.expandAll}
        </button>
      {/if}
    </div>
    <div class="flex flex-col gap-2.5">
      {#each p.talks as talk (talk.redacted_talk_id)}
        {const tid = $derived(talk.redacted_talk_id)}
        {const lines = $derived(talk.lines ?? [])}
        <details
          open={openIds.has(tid)}
          data-redacted-talk-details={String(tid)}
          ontoggle={(e) => onToggle(tid, e.currentTarget.open)}
          class={DET_C}
        >
          {@render talkSummary(talk, lines)}
          {#if lines.length > 0}
            <ol class="ui-stack-xs border-t border-warning-border/40 px-3 py-2.5">
              {#each lines as l, i (`${tid}:${l.dialog_node_id}:${l.seq_idx}`)}
                {@render rLine(talk, lines, l, i, ds.shouldAutoExpandRedactedTalk(talk))}
              {/each}
            </ol>
          {/if}
        </details>
      {/each}
    </div>
  </div>
{/if}
