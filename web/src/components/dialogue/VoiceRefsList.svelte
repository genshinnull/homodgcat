<script lang="ts" module>
  import type { SegmentedOption } from "@/components/shared";
  import type { DialogueVoiceRefView, VoiceConfigView } from "@/generated/types";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { VoiceAudioController } from "@/lib/voice-audio.svelte.ts";
  import * as va from "@/lib/voice-audio.ts";

  export interface VoiceMenuTarget {
    readonly lineKey: string;
    readonly voices: readonly DialogueVoiceRefView[];
  }
  export interface VoiceMenuController {
    readonly open: (trigger: HTMLElement, target: VoiceMenuTarget, isKeyboard?: boolean) => void;
    readonly preview: (trigger: HTMLElement, target: VoiceMenuTarget) => void;
    readonly scheduleClose: (trigger: HTMLElement, relatedTarget?: EventTarget | null) => void;
  }
  export interface VoiceRefsSharedProps {
    copiedId: string | null;
    onCopyPath: (id: string, path: string) => void;
    voiceConfig?: VoiceConfigView | null;
    voiceAudio?: va.VoiceAudioMap;
    voicePlayer?: VoiceAudioController;
  }
  export function buildVoiceLangOptions(
    cfg: VoiceConfigView | null | undefined,
    audio: va.VoiceAudioMap,
    voices: readonly DialogueVoiceRefView[],
  ): readonly SegmentedOption<string>[] {
    const avail = new Set(va.getAvailableLanguagesForRefs(cfg, audio, voices));
    if (!avail.size || !cfg) return [];
    const vt = i18n.t.dialogue.voice;
    return cfg.languages.map((value) => {
      const ok = avail.has(value);
      const name = va.getVoiceLanguageName(value, vt);
      const title = ok ? name : i18n.fmt(vt.languageUnavailable, { language: name });
      return { value, label: va.getVoiceLanguageLabel(value, vt), disabled: !ok, title };
    });
  }
</script>

<script lang="ts">
  import CircleAlert from "@lucide/svelte/icons/circle-alert";
  import Pause from "@lucide/svelte/icons/pause";
  import Play from "@lucide/svelte/icons/play";

  import { voiceLangToggle } from "@/components/dialogue/dialogue-ui.svelte";
  import { AnchoredPopover, copyBtn, pathWbr } from "@/components/shared";
  import * as Ic from "@/components/shared/icons.ts";
  import { orderVoiceRefs, splitVoicePath } from "@/lib/dialogue-script.ts";
  import { cn } from "@/lib/utils.ts";

  interface Props extends VoiceRefsSharedProps {
    asPopover?: boolean;
    lineKey?: string;
    voices?: readonly DialogueVoiceRefView[];
    copyIdPrefix?: string;
    onInteract?: () => void;
    hideLanguageSwitcher?: boolean;
    variant?: "popover" | "inline";
  }
  const ACT_C = "border-primary bg-primary text-primary-foreground hover:bg-primary";
  const IDLE_C =
    "border-primary/35 bg-primary/10 text-primary hover:border-primary hover:bg-primary hover:text-primary-foreground";
  const ERR_C = "border-destructive/50 text-destructive";
  const ERR_P = "text-[11px] text-destructive";
  const TRAV_C = "ui-chip justify-center font-sans text-[10px] font-medium text-foreground";
  const TRAV_P = `${TRAV_C} border-border bg-card`;
  const IDLE = [
    "border-border-subtle/80 bg-surface-subtle/50",
    "border-border-subtle bg-surface-subtle/75",
  ] as const;
  const SEEK_C =
    "h-10 min-w-24 flex-1 cursor-pointer py-3 accent-primary disabled:cursor-not-allowed disabled:opacity-50 sm:h-5 sm:py-1";
  const PLAY_M = {
    loading: [Ic.LoaderCircle, "loadingAudio", ACT_C],
    playing: [Pause, "pauseAudio", ACT_C],
    error: [CircleAlert, "playError", ERR_C],
    idle: [Play, "playAudio", IDLE_C],
    paused: [Play, "playAudio", IDLE_C],
  } as const;
  const DL_M = {
    loading: [Ic.LoaderCircle, "downloadingAudio"],
    error: [CircleAlert, "downloadError"],
    idle: [Ic.Download, "downloadAudio"],
  } as const;

  let p: Props = $props();
  let pop = $state<AnchoredPopover<VoiceMenuTarget> | undefined>();
  export const preview = (el: HTMLElement, t: VoiceMenuTarget) => pop?.preview(el, t);
  export const scheduleClose = (el: HTMLElement, rel: EventTarget | null = null) =>
    pop?.scheduleClose(el, rel);
  export const open = (el: HTMLElement, t: VoiceMenuTarget, kb = false) => pop?.open(el, t, kb);

  const vt = $derived(i18n.t.dialogue.voice);
  const vp = $derived(p.voicePlayer);
  const audio = $derived(p.voiceAudio ?? {});
  const travW = $derived(i18n.lang === "zh-Hans" ? "min-w-9" : "min-w-13");
  const audioOn = $derived(p.voiceConfig != null);
  const isPop = $derived(Boolean(p.asPopover) || (p.variant ?? "popover") === "popover");
  const StaticIc = $derived(audioOn ? Ic.VolumeOff : Ic.Volume2);
  const stCls = $derived(
    cn("size-3 shrink-0", audioOn ? "text-muted-foreground/65" : "text-muted-foreground/80"),
  );
  const sz = $derived(isPop ? ("md" as const) : ("xs" as const));
  const boxC = $derived(isPop ? "rounded-lg px-2 py-1.5" : "rounded-md px-2 py-1");
  const spin = (on: boolean) => cn("size-3", on && "animate-spin");
  const fmtT = (c: VoiceAudioController) =>
    `${va.formatVoiceTime(c.currentTime)} / ${va.formatVoiceDuration(c.duration)}`;
  const btn = (label: string, disabled: boolean, cls: string, onclick: () => void, pa?: "") => ({
    type: "button" as const,
    "data-size": sz,
    "data-popover-action": pa,
    disabled,
    "aria-label": label,
    title: label,
    onclick,
    class: cls,
  });
  function row(
    lk: string,
    pfx: string,
    hasA: boolean,
    lang: string | null,
    tap: () => void,
    v: DialogueVoiceRefView,
    i: number,
  ) {
    const sf = v.source_file;
    const key = va.voiceTakeKey(lk, sf);
    const ok = hasA && lang !== null && va.getVoiceAudioRev(audio, sf, lang) !== null;
    const st = ok && vp ? vp.getTakeStatus(key) : "idle";
    const dl = ok && vp && lang !== null ? vp.getDownloadStatus(key, lang) : "idle";
    const [PI, pK, pCls] = PLAY_M[st];
    const [DI, dK] = DL_M[dl];
    const act = Boolean(ok && vp?.isTakeActive(key));
    const lbl = v.gender === 2 ? vt.travelerAether : v.gender === 1 ? vt.travelerLumine : null;
    const cid = `${pfx}:${i}`;
    const pC = cn("ui-icon-btn disabled:cursor-not-allowed", ok && pCls);
    const dC = cn("ui-icon-btn disabled:cursor-wait disabled:opacity-60", dl === "error" && ERR_C);
    const pA = btn(
      ok ? vt[pK] : vt.audioUnavailable,
      !ok,
      pC,
      () => (
        tap(),
        ok && lang !== null && vp?.togglePlay({ lineKey: lk, takeKey: key, sourceFile: sf }, lang)
      ),
      isPop && ok ? "" : undefined,
    );
    const dA = btn(
      vt[dK],
      dl === "loading",
      dC,
      () => (tap(), lang !== null && void vp?.download(key, sf, lang)),
    );
    const copyO = {
      copied: p.copiedId === cid,
      onclick: () => (tap(), p.onCopyPath(cid, sf)),
      label: vt.copyVoicePath,
      copiedLabel: i18n.t.common.copied,
      size: sz,
      variant: (isPop || hasA ? "subtle" : "ghost") as "subtle" | "ghost",
      dataPopoverAction: isPop && !hasA,
    };
    const liC = cn(
      "flex flex-col gap-1.5",
      (isPop || hasA) && ["border", boxC, act ? "border-primary/45 bg-accent/25" : IDLE[+isPop]],
    );
    const tc = cn("shrink-0", travW, lbl ? (isPop ? TRAV_P : TRAV_C) : "inline-block");
    const parts = splitVoicePath(sf);
    return { ok, st, dl, act, lbl, tc, liC, pA, dA, copyO, PI, DI, parts };
  }
  const seekA = (c: VoiceAudioController, tap: () => void, tt: string) => ({
    type: "range" as const,
    min: "0",
    step: "0.05",
    max: c.duration > 0 ? c.duration : 1,
    value: c.currentTime,
    disabled: c.duration <= 0,
    "aria-label": vt.seekLabel,
    "aria-valuetext": tt,
    oninput: (e: Event & { currentTarget: HTMLInputElement }) => {
      tap();
      const n = parseFloat(e.currentTarget.value);
      if (Number.isFinite(n)) vp?.seek(n);
    },
    class: SEEK_C,
  });
</script>

{#snippet voiceBody(
  lk: string,
  vs: readonly DialogueVoiceRefView[],
  pfx: string,
  onInt?: () => void,
)}
  {const ordered = $derived(orderVoiceRefs(vs))}
  {const hasTrav = $derived(ordered.some((v) => v.gender === 1 || v.gender === 2))}
  {const langOpts = $derived(buildVoiceLangOptions(p.voiceConfig, audio, ordered))}
  {const hasA = $derived(audioOn && vp !== undefined && langOpts.length > 0)}
  {const lang = $derived(hasA ? (vp?.resolveLineLang(lk, ordered) ?? null) : null)}
  {const tap = () => onInt?.()}
  <div data-voice-cluster={isPop ? "" : undefined} class="flex flex-col gap-1.5">
    {#if hasA && !p.hideLanguageSwitcher && vp !== undefined}
      <div class="ui-between">
        {@render voiceLangToggle(langOpts, lang, (l) => (tap(), vp?.selectLanguage(l, lk)))}
      </div>
    {:else if isPop && audioOn && !hasA}
      <p class="px-0.5 text-[11px] text-muted-foreground">{vt.audioUnavailable}</p>
    {/if}
    <ul class="ui-stack-xs">
      {#each ordered as v, i (`${lk}:${i}:${v.source_file}`)}
        {const r = $derived(row(lk, pfx, hasA, lang, tap, v, i))}
        <li class={r.liC}>
          <div class="flex min-w-0 items-center justify-between gap-2">
            <div class={cn("flex min-w-0 flex-1 items-center", isPop ? "gap-2" : "gap-1.5")}>
              {#if hasA}<button {...r.pA}><r.PI class={spin(r.st === "loading")} /></button>
              {:else if !isPop}<StaticIc class={stCls} />{/if}
              {#if hasTrav}<span aria-hidden={r.lbl ? undefined : "true"} class={r.tc}>
                  {r.lbl ?? ""}
                </span>{/if}
              <code lang="en" class="min-w-0 flex-1 font-mono text-[11px] break-words select-all">
                {#if r.parts.dir}<span class="text-muted-foreground">
                    {@render pathWbr(r.parts.dir)}
                  </span>{/if}<span class="font-medium text-foreground">
                  {@render pathWbr(r.parts.filename)}
                </span>
              </code>
            </div>
            <div class={cn("flex shrink-0 items-center", isPop ? "gap-2" : "gap-1")}>
              {#if r.ok}<button {...r.dA}><r.DI class={spin(r.dl === "loading")} /></button>{/if}
              {@render copyBtn(r.copyO)}
            </div>
          </div>
          {#if r.act && vp !== undefined && r.st === "error"}
            <p role="status" class={ERR_P}>{vt.playError}</p>
          {:else if r.act && vp !== undefined}
            {const tt = $derived(fmtT(vp))}
            <div class="flex items-center gap-2 pt-0.5">
              <input {...seekA(vp, tap, tt)} /><span class="ui-meta-xs shrink-0 text-[10px]">
                {tt}
              </span>
            </div>
          {/if}
          {#if r.dl === "error"}<p role="status" class={ERR_P}>{vt.downloadError}</p>{/if}
        </li>
      {/each}
    </ul>
  </div>
{/snippet}

{#if p.asPopover}
  <AnchoredPopover
    bind:this={pop}
    align="end"
    hoverBridge
    showClose
    title={vt.popoverTitle}
    fallbackWidth={340}
    fallbackHeight={96}
    ariaLabel={vt.popoverTitle}
    preventHoverClose={(t: VoiceMenuTarget | null) =>
      t !== null && (vp?.isLinePlayingOrLoading(t.lineKey) ?? false)}
    class="w-max max-w-[min(36rem,calc(100dvw-1rem))] p-2"
  >
    {#snippet children(t: VoiceMenuTarget, { pin })}{@render voiceBody(
        t.lineKey,
        t.voices,
        `voice-pop:${t.lineKey}`,
        pin,
      )}{/snippet}
  </AnchoredPopover>
{:else}
  {@render voiceBody(p.lineKey ?? "", p.voices ?? [], p.copyIdPrefix ?? "", p.onInteract)}
{/if}
