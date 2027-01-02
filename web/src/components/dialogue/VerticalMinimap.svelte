<script lang="ts">
  import type { Attachment } from "svelte/attachments";

  import type { MinimapLineEntry, MinimapModel } from "@/lib/dialogue-script.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import { formatDialogueSpeaker } from "@/lib/text-render.ts";
  import { cn } from "@/lib/utils.ts";

  type PE = PointerEvent & { currentTarget: HTMLElement };
  const P = "pointer-events-none absolute";
  const ASIDE_C =
    "fixed top-[calc(var(--sticky-header-offset)+1rem)] right-2.5 bottom-20 z-20 hidden select-none lg:flex lg:items-stretch";
  const TIP_C =
    "pointer-events-none absolute top-[var(--p)] right-full mr-2.5 max-w-60 -translate-y-1/2 truncate rounded-md border border-border bg-popover px-2.5 py-1 text-xs font-medium text-popover-foreground shadow-md";
  const MOB_B = "select-none border-border bg-background lg:hidden";
  const MOB_N = "rounded-xl border px-1.5 py-0.5 shadow-xs";
  const MOB_S =
    "sticky top-[var(--sticky-header-offset,0px)] z-20 -mx-4 border-b px-4 py-1 sm:-mx-6 sm:px-6";
  const TRK =
    "relative flex cursor-pointer touch-none overflow-hidden rounded-full border border-border p-0.5 focus-visible:outline-offset-2";
  const SL_A = { role: "slider", tabindex: 0, "aria-valuemin": 1 } as const;
  const KEYS: Record<string, number> = { ArrowDown: 1, PageDown: 1, ArrowUp: -1, PageUp: -1 };
  const HKEYS: Record<string, number> = { ...KEYS, ArrowRight: 1, ArrowLeft: -1 };
  const TCK = { added: "bg-diff-add-foreground", modified: "bg-diff-mod-foreground" } as const;
  const AX = {
    v: {
      trk: `${TRK} h-full bg-card/90 shadow-sm backdrop-blur-xs`,
      ch: "relative h-full w-2 shrink-0 border-r border-border-subtle/70",
      bar: "relative h-full flex-1 overflow-hidden rounded-full",
      tick: "absolute rounded-xs top-[var(--p)] right-px left-px min-h-[5px] -translate-y-1/2",
      span: "absolute inset-x-0 top-[var(--s)] h-[var(--z)]",
      div: `${P} inset-x-0 top-[var(--p)] h-px bg-background/80`,
      app: `${P} mm-appendix right-0 bottom-0 top-[var(--s)] left-0`,
      sep: `${P} inset-x-0 top-[var(--p)] border-t-2 border-dashed border-foreground/75`,
      tgt: `${P} inset-x-0 top-[var(--p)] h-1 -translate-y-1/2 bg-primary shadow-xs`,
      lensFill: `${P} mm-lens-v inset-0 origin-top border-x border-foreground/70 bg-background/35 shadow-xs will-change-transform`,
      lensCap: `${P} mm-cap-v inset-0 will-change-transform`,
    },
    h: {
      trk: `${TRK} min-h-7 flex-col justify-center gap-0.5 bg-card px-1 py-1.5`,
      ch: "relative h-1.5 w-full",
      bar: "relative h-3 w-full overflow-hidden rounded-full",
      tick: "absolute rounded-xs inset-y-0 left-[var(--p)] min-w-[4px] -translate-x-1/2",
      span: "absolute inset-y-0 left-[var(--s)] w-[var(--z)]",
      div: `${P} inset-y-0 left-[var(--p)] w-px bg-background/80`,
      app: `${P} mm-appendix right-0 bottom-0 top-0 left-[var(--s)]`,
      sep: `${P} inset-y-0 left-[var(--p)] border-l-2 border-dashed border-foreground/75`,
      tgt: `${P} inset-y-0 left-[var(--p)] w-1 -translate-x-1/2 bg-primary shadow-xs`,
      lensFill: `${P} mm-lens-h inset-0 origin-left border-y border-foreground/70 bg-background/35 will-change-transform`,
      lensCap: `${P} mm-cap-h inset-0 will-change-transform`,
    },
  } as const;
  const clamp = (v: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, v));
  const pct = (n: number) => `${n * 100}%`;
  const readCssPx = (cs: CSSStyleDeclaration, prop: string): number => {
    const raw = cs.getPropertyValue(prop).trim();
    const n = parseFloat(raw);
    if (Number.isNaN(n)) return 0;
    if (raw.endsWith("rem")) return n * (parseFloat(cs.fontSize) || 16);
    return raw.endsWith("px") ? n : 0;
  };
  let p: {
    model: MinimapModel;
    visibleLines: readonly MinimapLineEntry[];
    scriptContainer: HTMLElement | null;
    changesMode: boolean;
    targetLineIndex: number | null;
    stickyMobile?: boolean;
    showMobile?: boolean;
    stickyOffset?: number;
    onScrubToLine: (line: MinimapLineEntry, options?: { readonly dragging: boolean }) => void;
  } = $props();
  let lensTop = $state(0);
  let lensH = $state(0.2);
  let hoverFrac = $state<number | null>(null);
  let dragging = $state(false);
  let rafId: number | null = null;
  let lastScrubbed: MinimapLineEntry | null = null;
  const rt = $derived(i18n.t.dialogue.reader);
  const m = $derived(p.model);
  const tot = $derived(m.totalVisibleLines);
  const nLines = $derived(p.visibleLines.length);
  const ti = $derived(p.targetLineIndex);
  const targetFrac = $derived(ti !== null && nLines ? (ti + 0.5) / nLines : null);
  const currentLine = $derived(clamp(Math.round(lensTop * tot) + 1, 1, tot));
  const mobCls = $derived(cn(MOB_B, p.stickyMobile === false ? MOB_N : MOB_S));
  const hoverTooltip = $derived.by(() => {
    if (hoverFrac === null || !nLines) return "";
    const idx = clamp(Math.floor(hoverFrac * nLines), 0, nLines - 1);
    const it = p.visibleLines[idx]!;
    const isL = "line" in it;
    const sp = isL
      ? (formatDialogueSpeaker(it.line)?.displayName ?? rt.narratorLabel)
      : (it.primaryCueLabel ?? rt.unvoicedLineLabel);
    const step = it.subquestLabel || (it.isUnattached ? rt.unattachedConversations : null);
    const head = i18n.fmt(rt.minimapTooltip, { index: idx + 1, speaker: sp });
    return step ? `${head} · ${step}` : head;
  });
  function syncLens() {
    rafId = null;
    if (typeof window === "undefined" || !p.scriptContainer) return;
    const cs = getComputedStyle(document.documentElement);
    const hdrOff = readCssPx(cs, "--sticky-header-offset");
    const dlgOff =
      p.stickyOffset !== undefined ? p.stickyOffset : readCssPx(cs, "--dialogue-sticky-offset");
    const off = hdrOff + dlgOff;
    const r = p.scriptContainer.getBoundingClientRect();
    const h = Math.max(1, r.height);
    lensH = clamp(Math.max(80, window.innerHeight - off) / h, 0.04, 1);
    lensTop = clamp(Math.max(0, off - r.top) / h, 0, Math.max(0, 1 - lensH));
  }
  const scheduleLens = () =>
    typeof window !== "undefined" && rafId === null && (rafId = requestAnimationFrame(syncLens));
  const bindLens: Attachment = () => {
    void nLines;
    void p.stickyOffset;
    scheduleLens();
    const obs = typeof ResizeObserver !== "undefined" ? new ResizeObserver(scheduleLens) : null;
    if (p.scriptContainer) obs?.observe(p.scriptContainer);
    return () => (
      obs?.disconnect(),
      rafId !== null && cancelAnimationFrame(rafId),
      void (rafId = null)
    );
  };
  function onPtr(e: PE, v: boolean, start = false) {
    if (start) {
      [dragging, lastScrubbed] = [true, null];
      e.currentTarget.setPointerCapture(e.pointerId);
    }
    const r = e.currentTarget.getBoundingClientRect();
    const [pos, dim] = v ? [e.clientY - r.top, r.height] : [e.clientX - r.left, r.width];
    const f = clamp(pos / Math.max(1, dim), 0, 1);
    if (v) hoverFrac = f;
    if (!start && !dragging) return;
    const t = p.visibleLines[Math.floor(clamp(f, 0, 0.9999) * nLines)];
    if (t) p.onScrubToLine((lastScrubbed = t), { dragging: true });
  }
  function onPtrUp(e: PE) {
    if (!dragging) return;
    dragging = false;
    if (e.currentTarget.hasPointerCapture(e.pointerId))
      e.currentTarget.releasePointerCapture(e.pointerId);
    if (lastScrubbed) p.onScrubToLine(lastScrubbed, { dragging: false });
    lastScrubbed = null;
  }
  function onKey(e: KeyboardEvent, v: boolean) {
    const dir = (v ? KEYS : HKEYS)[e.key] ?? 0;
    if (!dir) return;
    e.preventDefault();
    const [maxI, step] = [Math.max(0, tot - 1), Math.max(1, Math.round(tot * 0.05))];
    const next = p.visibleLines[clamp(Math.round(lensTop * maxI) + dir * step, 0, maxI)];
    if (next) p.onScrubToLine(next, { dragging: false });
  }
  const bandCls = (s: string, muted: boolean) =>
    cn(s, "bg-[var(--bg)]", muted ? "opacity-[0.18]" : "opacity-[0.78]");
</script>

{#snippet track(ax: "v" | "h")}
  {const v = $derived(ax === "v")}
  {const c = $derived(AX[ax])}
  {const unatt = $derived(m.unattachedStartFrac)}
  <div
    {...SL_A}
    aria-label={rt.minimapAriaLabel}
    aria-orientation={v ? "vertical" : "horizontal"}
    aria-valuemax={tot}
    aria-valuenow={currentLine}
    onpointerdown={(e) => onPtr(e, v, true)}
    onpointermove={(e) => (v || dragging) && onPtr(e, v)}
    onpointerup={onPtrUp}
    onpointercancel={onPtrUp}
    onpointerleave={v ? () => !dragging && (hoverFrac = null) : undefined}
    onkeydown={(e) => onKey(e, v)}
    class={cn(c.trk, v && (p.changesMode ? "w-8" : "w-7"))}
  >
    {#if p.changesMode && (v || m.changeTicks.length > 0)}
      <div aria-hidden="true" class={c.ch}>
        {#each m.changeTicks as t (`${ax}-${t.convKey}-${t.nodeId}-${t.visibleIndex}`)}
          <span style:--p={pct(t.posFrac)} class={cn(c.tick, TCK[t.kind])}></span>
        {/each}
      </div>
    {/if}
    <div aria-hidden="true" class={c.bar}>
      {#each m.bands as b, i (`${ax}b-${i}`)}
        {const z = $derived(pct(Math.max(0.005, b.endFrac - b.startFrac)))}
        {const bc = $derived(bandCls(c.span, b.isMuted))}
        <span style:--s={pct(b.startFrac)} style:--z={z} style:--bg={b.color} class={bc}></span>
      {/each}
      {#each m.dividers as d (`${ax}d-${d.subquestId}`)}
        <span style:--p={pct(d.posFrac)} class={c.div}></span>
      {/each}
      {#if unatt !== null}
        <span style:--s={pct(unatt)} class={c.app}></span>
        {#if unatt > 0}<span style:--p={pct(unatt)} class={c.sep}></span>{/if}
      {/if}
      {#if targetFrac !== null}<span style:--p={pct(targetFrac)} class={c.tgt}></span>{/if}
      {const lensEnd = $derived(Math.min(1, lensTop + lensH))}
      <div style:--lens-pos={pct(lensTop)} style:--lens-scale={lensH} class={c.lensFill}></div>
      <div style:--lens-pos={pct(lensTop)} class={c.lensCap}>
        <span
          class={
            v
              ? "absolute inset-x-0 top-0 h-px bg-foreground/75"
              : "absolute inset-y-0 left-0 w-px bg-foreground/75"
          }
        ></span>
      </div>
      <div style:--lens-pos={pct(lensEnd)} class={c.lensCap}>
        <span
          class={
            v
              ? "absolute inset-x-0 -top-px h-px bg-foreground/75"
              : "absolute inset-y-0 -left-px w-px bg-foreground/75"
          }
        ></span>
      </div>
    </div>
  </div>
{/snippet}
<svelte:window onscroll={scheduleLens} onresize={scheduleLens} />
{#if tot > 0}
  <aside {@attach bindLens} aria-label={rt.minimapAriaLabel} class={ASIDE_C}>
    {#if hoverFrac !== null && hoverTooltip}
      {const tipP = $derived(pct(clamp(hoverFrac, 0.04, 0.92)))}
      <div role="tooltip" style:--p={tipP} class={TIP_C}>{hoverTooltip}</div>
    {/if}
    {@render track("v")}
  </aside>
  {#if p.showMobile !== false}
    <div aria-label={rt.minimapAriaLabel} class={mobCls}>{@render track("h")}</div>
  {/if}
{/if}

<style>
  .mm-lens-v {
    transform: translate3d(0, var(--lens-pos), 0) scaleY(var(--lens-scale));
  }
  .mm-lens-h {
    transform: translate3d(var(--lens-pos), 0, 0) scaleX(var(--lens-scale));
  }
  .mm-cap-v {
    transform: translate3d(0, var(--lens-pos), 0);
  }
  .mm-cap-h {
    transform: translate3d(var(--lens-pos), 0, 0);
  }
  .mm-appendix {
    background-color: color-mix(in oklch, var(--muted) 32%, transparent);
    background-image: repeating-linear-gradient(
      -45deg,
      color-mix(in oklch, var(--foreground) 16%, transparent) 0 2px,
      transparent 2px 5px
    );
  }
</style>
