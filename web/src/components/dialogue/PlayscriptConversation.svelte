<script lang="ts">
  import CircleAlert from "@lucide/svelte/icons/circle-alert";
  import CircleCheck from "@lucide/svelte/icons/circle-check";
  import Heart from "@lucide/svelte/icons/heart";
  import Pause from "@lucide/svelte/icons/pause";
  import Play from "@lucide/svelte/icons/play";
  import ScrollText from "@lucide/svelte/icons/scroll-text";

  import * as dui from "@/components/dialogue/dialogue-ui.svelte";
  import type { LineActionTarget } from "@/components/dialogue/LineActionPopover.svelte";
  import type { SpeakerMenuTarget } from "@/components/dialogue/SpeakerActionPopover.svelte";
  import VoiceRefsList, {
    type VoiceMenuController,
    type VoiceMenuTarget,
    type VoiceRefsSharedProps,
  } from "@/components/dialogue/VoiceRefsList.svelte";
  import AnnotatedText from "@/components/search/AnnotatedText.svelte";
  import DiffView from "@/components/search/DiffView.svelte";
  import { AppLink, type HistoryTarget } from "@/components/shared";
  import * as Ic from "@/components/shared/icons.ts";
  import type * as T from "@/generated/types";
  import { createBilingualGridAttachment } from "@/lib/bilingual-grid.ts";
  import * as ds from "@/lib/dialogue-script.ts";
  import * as du from "@/lib/dialogue-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Channel, Locale } from "@/lib/search-url.ts";
  import { formatDialogueSpeaker } from "@/lib/text-render.ts";
  import { cn } from "@/lib/utils.ts";
  import * as va from "@/lib/voice-audio.ts";

  type Str = string | null;
  type S3 = readonly [Str, Str, Str];
  type Line = T.DialogueLineView;
  type Group = ds.PlayscriptGroup;
  type Hint = ds.ExitSinkHint;
  type ActMode = "inline" | "choice" | "floating";
  type VoiceBtnItem = {
    readonly menu: VoiceMenuController;
    readonly target: VoiceMenuTarget;
    readonly directRef: T.DialogueVoiceRefView | null;
    readonly audioOn: boolean;
    readonly playable: boolean;
    readonly playing: boolean;
    readonly loading: boolean;
    readonly paused: boolean;
    readonly error: boolean;
    readonly label: string;
    readonly title: string | undefined;
    readonly Icon: dui.IconComp;
    readonly cls: string;
    readonly iCls: string;
    readonly pillLabel?: string;
    readonly key: string;
  };
  type VoiceTwinsControl = {
    readonly kind: "twins";
    readonly menu: VoiceMenuController;
    readonly target: VoiceMenuTarget;
    readonly items: readonly VoiceBtnItem[];
    readonly playing: boolean;
    readonly paused: boolean;
    readonly Icon: dui.IconComp;
    readonly wrapCls: string;
    readonly prefixCls: string;
    readonly iCls: string;
  };
  type VoiceColControl =
    | { readonly kind: "button"; readonly item: VoiceBtnItem }
    | VoiceTwinsControl;

  interface Props extends Omit<VoiceRefsSharedProps, "onCopyPath"> {
    channel: Channel;
    conversation: T.ConversationView;
    locale: Locale;
    secondaryLocale: Locale | null;
    showTechIds: boolean;
    changesMode?: boolean;
    diffDisplayMode?: "diff" | "latest";
    selectedSpeakers?: ReadonlySet<string>;
    speakerColors?: ReadonlyMap<string, string>;
    highlightedLineKey?: string | null;
    duplicateNodeIds?: ReadonlySet<number>;
    showConversationHeader?: boolean;
    onOpenHistory: (target: HistoryTarget) => void;
    onOpenSpeakerMenu?: (trigger: HTMLElement, target: SpeakerMenuTarget) => void;
    onOpenLineMenu?: (trigger: HTMLElement, target: LineActionTarget, isKeyboard?: boolean) => void;
    voiceMenu?: VoiceMenuController;
    onJumpToNode: (convKey: string, nodeId: number) => void;
    onCopyPermalink: (convKey: string, nodeId: number) => void;
    onCopyLine: (id: string, text: string) => void;
  }
  const DLG_A = { "aria-haspopup": "dialog", "aria-expanded": "false" } as const;
  const VOICE_OK =
    "border-border-subtle bg-card text-foreground/80 hover:border-primary/50 hover:bg-accent hover:text-primary";
  const VOICE_PLAY = "border-primary/50 bg-accent text-primary shadow-xs";
  const VOICE_PAUSE = "border-border bg-accent/60 text-accent-foreground";
  const VOICE_ERR = "border-destructive/50 bg-destructive/5 text-destructive";
  const VOICE_OFF = "text-muted-foreground/65";
  const VOICE_NONE = "text-muted-foreground/65 hover:text-muted-foreground";
  const TWIN_OK = "text-foreground/80 hover:bg-accent hover:text-primary";
  const TWIN_PLAY = "bg-accent font-semibold text-primary";
  const TWIN_PAUSE = "bg-accent/60 text-accent-foreground";
  const TWIN_ERR = "bg-destructive/10 text-destructive";
  const TWIN_NONE = "text-muted-foreground/55 hover:bg-muted/60 hover:text-muted-foreground";
  const CH_TONE = [
    ["border-border text-foreground/80", "text-muted-foreground"],
    ["border-border-subtle text-muted-foreground", "text-muted-foreground/80"],
  ] as const;
  const SPOT_BG =
    "border-l-[3px] border-l-[var(--spot-color)] bg-[color-mix(in_oklch,var(--spot-color)_10%,transparent)] dark:bg-[color-mix(in_oklch,var(--spot-color)_16%,transparent)]";
  const SEC_CELL = "ui-stack-xs ui-bilingual-split relative min-w-0";
  const ART_C =
    "ui-scroll-target ui-stack-sm rounded-xl border border-border-subtle bg-card/70 px-3.5 py-3 transition-colors sm:px-4";
  const LINE_BASE =
    "ui-scroll-target group/line relative rounded-lg border-l-2 px-2.5 py-1.5 transition-colors";
  const DOT_C = "mt-1 inline-block size-2 shrink-0 self-start rounded-full";
  const MUTED_XS = "text-xs break-words text-muted-foreground";
  const SPK_NAME_PRI = "text-sm font-semibold break-words text-foreground";
  const SPK_NAME_SEC =
    "text-[0.8125rem] font-medium break-words text-foreground/80 md:text-sm md:font-semibold md:text-foreground";
  const SPK_LINK =
    "underline decoration-muted-foreground/45 decoration-dotted underline-offset-4 group-hover/spk:text-primary group-hover/spk:decoration-primary/60 group-hover/spk:decoration-solid";
  const MORE_C =
    "ui-icon-btn ui-hit-expand border-transparent bg-transparent text-muted-foreground/65 hover:text-foreground sm:hidden";
  const SPK_BTN =
    "group/spk inline-flex max-w-full cursor-pointer flex-col items-start rounded-md text-left leading-snug focus-visible:outline-offset-2";
  const BACK_C =
    "ui-chip rounded-md border-border px-2 py-0.5 font-mono font-medium text-primary hover:border-primary/50 hover:bg-accent";
  const EXIT_C =
    "ui-chip rounded-md px-2 py-0.5 text-muted-foreground hover:border-primary/40 hover:text-primary";
  const SEC_SPK_C = "min-w-0 md:border-l md:border-border-subtle md:pl-4";
  const OPEN_C = "ui-icon-btn hover:border-primary/40 hover:text-primary";
  const HR_C = "my-1.5 border-0 border-t border-dashed border-border-subtle";
  const HOV_BG = "bg-accent/25";
  let p: Props = $props();
  const dt = $derived(i18n.t.dialogue);
  const vt = $derived(dt.voice);
  const conv = $derived(p.conversation);
  const cKey = $derived(conv.conversation_key);
  const sec = $derived(p.secondaryLocale);
  const changes = $derived(p.changesMode ?? false);
  const voiceAudio = $derived(p.voiceAudio ?? {});
  const priLang = $derived(dui.localeToHtmlLang(p.locale));
  const secLang = $derived(sec ? dui.localeToHtmlLang(sec) : "en");
  const hasSec = $derived(sec !== null);
  const noSecT = $derived(sec ? i18n.fmt(i18n.t.search.results.noSecondary, { locale: sec }) : "");
  const hasCols = $derived(Boolean(p.speakerColors?.size));
  const priSpkC = $derived(hasSec ? "min-w-0 md:pr-4" : undefined);
  const vr = $derived.by(() => {
    const { voiceConfig, voicePlayer, copiedId, onCopyLine: onCopyPath, locale } = p;
    const variant = "inline" as const;
    return {
      voiceConfig,
      voiceAudio,
      voicePlayer,
      copiedId,
      onCopyPath,
      locale,
      secondaryLocale: sec,
      variant,
    };
  });
  let hoveredRow = $derived.by<number | null>(() => (void hasSec, null));
  let pinnedRow = $derived.by<number | null>(() => (void hasSec, null));
  const isWide = () => hasSec && typeof window !== "undefined" && window.innerWidth >= 768;
  const onResize = () => !isWide() && ([hoveredRow, pinnedRow] = [null, null]);
  const attachBiRows = createBilingualGridAttachment({
    onHover: (row) => (hoveredRow = isWide() ? row : null),
    onTogglePin: (row) => isWide() && (pinnedRow = pinnedRow === row ? null : row),
  });
  const groups = $derived(ds.groupConversationLines(conv.lines ?? [], hasSec));
  const dividers = $derived(ds.findNarratorDividerNodeIds(conv));
  const isDiv = (id?: number) => id !== undefined && dividers.has(id);
  const origin = $derived.by(() => {
    const [k, raw] = [conv.origin_kind ?? null, (conv.origin_label ?? "").trim()];
    let text = k ? dt.origins[k] : raw;
    if (k === "gift_set") text = i18n.fmt(dt.origins.gift_set, { label: raw || "—" });
    if (!text) return null;
    let tone: string | false = k !== "narrator" && "border-border text-foreground";
    if (k === "gift_set") tone = "border-primary/35 bg-accent/45 text-accent-foreground";
    const cls = cn("archival-pill py-0.5 font-medium", tone);
    return { text, lang: k == null ? priLang : undefined, cls };
  });
  const urlOpts = $derived({ channel: p.channel, locale: p.locale, secondaryLocale: sec });
  const convHref = $derived(du.buildDialogueConversationUrl(cKey, urlOpts));
  const jump = (id: number) => p.onJumpToNode(cKey, id);
  const spkF = (g: Group, pri: boolean): S3 =>
    pri
      ? [g.speakerName, g.overrideSpeakerName, g.titleSpeakerName]
      : [g.secondarySpeakerName, g.secondaryOverrideSpeakerName, g.secondaryTitleSpeakerName];
  const speakerOf = (g: Group, pri: boolean) => {
    const [speaker_name, override_speaker_name, title_speaker_name] = spkF(g, pri);
    return formatDialogueSpeaker({ speaker_name, override_speaker_name, title_speaker_name });
  };
  const spotC = (n?: Str) =>
    n && (!p.selectedSpeakers?.size || p.selectedSpeakers.has(n))
      ? (p.speakerColors?.get(n) ?? null)
      : null;
  const dotC = (a: Str) => cn(DOT_C, a ? "bg-[var(--dot-color)]" : "bg-muted-foreground/35");
  const backLbl = (node: number) => i18n.fmt(dt.reader.backEdgeJump, { node });
  const exitLbl = (h: Hint, pri: boolean) =>
    i18n.fmt(dt.reader.orExitHint, {
      text: (pri ? h.text : h.secondaryText || h.text) || `#${h.targetNodeId}`,
    });
  const scoped = (scope: string, action: string) => i18n.fmt(vt.scopedAction, { scope, action });
  const vCol = (v: boolean, withMore: boolean) =>
    cn(
      "relative shrink-0 items-start justify-end gap-0.5",
      v ? "flex" : withMore ? "flex sm:hidden" : "hidden",
    );
  const grpCls = (d: number) => {
    const b = d > 0 && "border-l-2 border-border pl-3";
    return cn("flex flex-col gap-1.5", b, dui.DEPTH_MARGIN[Math.min(d, 4)]);
  };
  function openSpkMenu(el: HTMLElement, g: Group, pri: boolean, displayName: string) {
    const [speakerName, overrideSpeakerName, titleSpeakerName] = spkF(g, pri);
    const nid = g.lines[0]?.dialog_node_id;
    const [locale, secondaryLocale] = pri ? [p.locale, sec] : [sec!, p.locale];
    const spotlightSpeakerName = pri ? undefined : g.speakerName;
    p.onOpenSpeakerMenu?.(el, {
      speakerName,
      overrideSpeakerName,
      titleSpeakerName,
      channel: p.channel,
      displayName,
      spotlightSpeakerName,
      locale,
      secondaryLocale,
      convKey: cKey,
      ...(nid !== undefined ? { nodeId: nid } : {}),
    });
  }
  function resolveCond(c: T.ConditionBadgeView): readonly [dui.IconComp, string, string?] | null {
    const [ct, k] = [dt.conditions, c.kind];
    if ((k === "quest_complete" || k === "quest_active") && c.quest_id != null) {
      const title = c.quest_title?.trim() || `quest:${c.quest_id}`;
      const u = du.buildDialogueCollectionUrl(`quest:${c.quest_id}`, urlOpts);
      return [k === "quest_complete" ? CircleCheck : ScrollText, i18n.fmt(ct[k], { title }), u];
    }
    if (k === "time_day") return [Ic.Sun, ct.time_day];
    if (k === "time_night") return [Ic.Moon, ct.time_night];
    if (k === "fetter_level" && c.level != null)
      return [Heart, i18n.fmt(ct.fetter_level, { level: c.level })];
    if (k !== "active_avatar") return null;
    const name = c.label?.trim();
    return [Ic.User, name ? i18n.fmt(ct.active_avatar_named, { name }) : ct.active_avatar];
  }
  const conds = $derived(
    (conv.conditions ?? []).flatMap((c, i) => {
      const r = resolveCond(c);
      const k = `c:${cKey}:${c.kind}:${c.quest_id ?? ""}:${c.level ?? ""}:${c.label ?? ""}:${i}`;
      return r ? [[k, ...r] as const] : [];
    }),
  );
  function buildBtnItem(
    key: string,
    colLocale: Locale,
    voices: readonly T.DialogueVoiceRefView[],
    opts: {
      directRef: T.DialogueVoiceRefView | null;
      pillLabel?: string;
      playable: boolean;
      keySuffix?: string;
    },
  ): VoiceBtnItem {
    const menu = p.voiceMenu!;
    const vp = p.voicePlayer;
    const audioOn = p.voiceConfig != null;
    const { directRef, pillLabel, playable, keySuffix } = opts;
    const st: va.VoicePlaybackStatus = directRef
      ? (vp?.getTakeStatus(va.voiceTakeKey(key, directRef.source_file), colLocale) ?? "idle")
      : playable && vp
        ? vp.isLinePlayingOrLoading(key, colLocale)
          ? vp.status
          : vp.isLinePaused(key, colLocale)
            ? "paused"
            : vp.isLineError(key, colLocale)
              ? "error"
              : "idle"
        : "idle";
    const loading = st === "loading";
    const playing = st === "playing";
    const paused = st === "paused";
    const error = st === "error";
    const live = playing || loading;
    const Icon: dui.IconComp = loading
      ? Ic.LoaderCircle
      : playing
        ? directRef
          ? Pause
          : Ic.Volume2
        : paused
          ? directRef
            ? Play
            : Ic.Volume2
          : error
            ? CircleAlert
            : audioOn && !playable
              ? Ic.VolumeOff
              : Ic.Volume2;
    const unavailPop = !directRef && audioOn && !playable;
    const baseAction = directRef
      ? loading
        ? vt.loadingAudio
        : playing
          ? vt.pauseAudio
          : error
            ? vt.playError
            : vt.playAudio
      : live
        ? vt.playingVoicePopover
        : paused
          ? vt.pausedVoicePopover
          : error
            ? vt.playError
            : unavailPop
              ? i18n.fmt(vt.audioUnavailablePopover, { locale: colLocale })
              : vt.openVoicePopover;
    const scope = pillLabel
      ? hasSec && !unavailPop
        ? `${colLocale} · ${pillLabel}`
        : pillLabel
      : hasSec && !unavailPop
        ? colLocale
        : null;
    const label = scope ? scoped(scope, baseAction) : baseAction;
    const tone = live
      ? VOICE_PLAY
      : paused
        ? VOICE_PAUSE
        : error
          ? VOICE_ERR
          : !audioOn
            ? VOICE_OFF
            : playable
              ? VOICE_OK
              : VOICE_NONE;
    const twinTone = live
      ? TWIN_PLAY
      : paused
        ? TWIN_PAUSE
        : error
          ? TWIN_ERR
          : playable
            ? TWIN_OK
            : TWIN_NONE;
    const cls = pillLabel
      ? cn("ui-voice-twin-btn", twinTone)
      : cn("ui-icon-btn border-transparent bg-transparent", tone);
    const iCls = cn(
      "size-3.5",
      loading ? "animate-spin" : playing && !directRef && "motion-safe:animate-pulse",
    );
    const title = live || paused || error || (audioOn && !playable) ? label : undefined;
    const target: VoiceMenuTarget = { lineKey: key, voices, locale: colLocale };
    const itemKey = `${key}:${colLocale}:${keySuffix ?? voices[0]?.source_file ?? ""}`;
    return {
      menu,
      target,
      directRef,
      audioOn,
      playable,
      playing: live,
      loading,
      paused,
      error,
      label,
      title,
      Icon,
      cls,
      iCls,
      pillLabel,
      key: itemKey,
    };
  }
  function voiceColInfo(line: Line, key: string, colLocale: Locale): VoiceColControl | null {
    const voices = ds.orderVoiceRefs(line.voices);
    if (p.showTechIds || !voices.length || !p.voiceMenu) return null;
    const audioOn = p.voiceConfig != null;
    const playableVoices = audioOn
      ? voices.filter((v) =>
          va.hasVoiceAudioForRef(p.voiceConfig, voiceAudio, v.source_file, colLocale),
        )
      : [];
    if (
      audioOn &&
      p.voicePlayer !== undefined &&
      va.isGenderedTwinRefs(voices) &&
      playableVoices.length > 0
    ) {
      const target: VoiceMenuTarget = { lineKey: key, voices, locale: colLocale };
      const items = voices.map((v) => {
        const ok = va.hasVoiceAudioForRef(p.voiceConfig, voiceAudio, v.source_file, colLocale);
        const pillLabel = v.gender === 2 ? vt.travelerAether : vt.travelerLumine;
        return buildBtnItem(key, colLocale, voices, {
          directRef: ok ? v : null,
          pillLabel,
          playable: ok,
          keySuffix: v.source_file,
        });
      });
      const loading = items.some((i) => i.loading);
      const playing = items.some((i) => i.playing && !i.loading);
      const live = loading || playing;
      const paused = !live && items.some((i) => i.paused);
      const error = !live && !paused && items.some((i) => i.error);
      const Icon: dui.IconComp = loading ? Ic.LoaderCircle : error ? CircleAlert : Ic.Volume2;
      const wrapCls = cn(
        "ui-voice-twins",
        live
          ? "border-primary/50 shadow-xs"
          : paused
            ? "border-border"
            : error
              ? "border-destructive/50"
              : "border-border-subtle",
      );
      const prefixCls = cn(
        "inline-flex w-6 shrink-0 items-center justify-center rounded-l-[5px]",
        live
          ? "bg-accent/45 text-primary"
          : paused
            ? "bg-accent/30 text-accent-foreground"
            : error
              ? "bg-destructive/8 text-destructive"
              : "bg-surface-subtle/50 text-muted-foreground/80",
      );
      const iCls = cn(
        "size-3.5 shrink-0",
        loading ? "animate-spin" : playing && "motion-safe:animate-pulse",
      );
      return {
        kind: "twins",
        menu: p.voiceMenu,
        target,
        items,
        playing: live,
        paused,
        Icon,
        wrapCls,
        prefixCls,
        iCls,
      };
    }
    const directRef =
      audioOn && p.voicePlayer !== undefined && voices.length === 1 && playableVoices.length === 1
        ? voices[0]!
        : null;
    return {
      kind: "button",
      item: buildBtnItem(key, colLocale, voices, {
        directRef,
        playable: playableVoices.length > 0,
      }),
    };
  }
  function handleVoiceClick(el: HTMLElement, vb: VoiceBtnItem, kb: boolean): void {
    const vp = p.voicePlayer;
    if (vb.directRef && vp) {
      const takeKey = va.voiceTakeKey(vb.target.lineKey, vb.directRef.source_file);
      if (vp.isTakePlayingOrLoading(takeKey, vb.target.locale)) {
        vp.pause();
        vb.menu.close(false);
        return;
      }
      vp.togglePlay(
        { lineKey: vb.target.lineKey, takeKey, sourceFile: vb.directRef.source_file },
        vb.target.locale,
      );
      vb.menu.pinOpen(el, vb.target, kb);
      return;
    }
    vb.menu.open(el, vb.target, kb);
  }
  function lineState(g: Group, line: Line) {
    const key = `${cKey}#${line.dialog_node_id}`;
    const ck = ds.resolveLineChangeKind(line);
    const isTarget = p.highlightedLineKey === key;
    const sp = line.speaker_name;
    const spot = Boolean(p.selectedSpeakers?.size && sp && p.selectedSpeakers.has(sp));
    const pinned = hasSec && pinnedRow === line.seq_idx;
    const playing = p.voicePlayer?.isLinePlayingOrLoading(key) ?? false;
    const hov = hasSec && !pinned && hoveredRow === line.seq_idx;
    const tone = (() => {
      if (changes && ck === "modified") return "border-l-diff-mod-border bg-diff-mod/25";
      if (changes && ck) return "border-l-diff-add-border bg-diff-add/25";
      if (isTarget) return "border-l-primary bg-accent/55";
      if (pinned) return "border-l-primary bg-accent/50";
      if (playing) return "border-l-primary/70 bg-accent/30";
      if (spot) return cn(SPOT_BG, g.isChoice && "ring-1 ring-border-subtle/70 ring-inset");
      if (g.isPairedExit)
        return cn(
          "border-l-border-subtle ring-1 ring-border-subtle/60 ring-inset",
          hov ? HOV_BG : "bg-surface-subtle/30",
        );
      if (g.isChoice)
        return cn(
          "border-l-border ring-1 ring-border-subtle/85 ring-inset",
          hov ? HOV_BG : "bg-surface-subtle/45",
        );
      return cn("border-l-transparent", hov ? HOV_BG : "hover:bg-surface-subtle/60");
    })();
    const cls = cn(LINE_BASE, tone, isTarget && "border-l-primary ring-2 ring-primary/60");
    const spotColor = (!(changes && ck) && spot && !isTarget && spotC(sp)) || "var(--primary)";
    const [priChg, secChg] = [line.change?.kind ?? null, line.secondary?.change?.kind ?? null];
    return { key, ck, spot, pinned, playing, cls, spotColor, priChg, secChg };
  }
  const actOpts = (l: Line, mode?: ActMode, hasVoiceButton?: boolean, cls?: string) => {
    const [nid, sTxt] = [l.dialog_node_id, l.secondary?.text];
    const [copyLineId, copyLinkId] = [`line:${cKey}:${nid}`, `link:${cKey}:${nid}`];
    const txt = hasSec && sTxt ? `${l.text ?? ""}\n${sTxt}` : (l.text ?? "");
    const onCopyLine = () => p.onCopyLine(copyLineId, txt);
    const onCopyPermalink = () => p.onCopyPermalink(cKey, nid);
    const onOpenHistory = () =>
      p.onOpenHistory({ textKey: l.text_key, textSource: "TextMap", ...urlOpts });
    return {
      copiedId: p.copiedId,
      copyLineId,
      copyLinkId,
      mode,
      hasVoiceButton,
      class: cls,
      onCopyLine,
      onCopyPermalink,
      onOpenHistory,
    };
  };
  const openLineMenu = (el: HTMLElement, l: Line, kb: boolean) => {
    const o = actOpts(l);
    p.onOpenLineMenu?.(
      el,
      {
        copyLineId: o.copyLineId,
        copyLinkId: o.copyLinkId,
        onCopyLine: o.onCopyLine,
        onCopyPermalink: o.onCopyPermalink,
        onOpenHistory: o.onOpenHistory,
      },
      kb,
    );
  };
</script>

<svelte:window onresize={onResize} />
{#snippet spkBlk(g: Group, isPri: boolean, hideNarrator: boolean)}
  {const sig = $derived(speakerOf(g, isPri))}
  {const lang = $derived(isPri ? priLang : secLang)}
  {const acc = $derived(isPri ? spotC(g.speakerName) : null)}
  {const hasDot = $derived(acc !== null || (isPri && hasCols && g.speakerName !== null))}
  {#if sig !== null}
    {const tip = $derived(ds.buildSpeakerTooltip(sig, i18n.lang, i18n.t))}
    {#snippet inner(isBtn: boolean)}
      <div class="flex min-w-0 flex-wrap items-baseline gap-x-1.5 gap-y-0.5">
        {#if hasDot}
          <span style:--dot-color={acc ?? undefined} class={dotC(acc)} aria-hidden="true"></span>
        {/if}
        {#if sig.rolePrefix !== null}
          <span {lang} class={cn("font-medium", MUTED_XS)}>{sig.rolePrefix}</span>
          <span class="shrink-0 text-xs text-muted-foreground" aria-hidden="true">→</span>
        {/if}
        <span {lang} class={cn(isPri ? SPK_NAME_PRI : SPK_NAME_SEC, isBtn && SPK_LINK)}>
          {sig.displayName}
        </span>
        {#if isBtn}
          <Ic.ChevronDown
            class="size-3 shrink-0 self-center text-muted-foreground/55 transition-colors group-hover/spk:text-primary"
            aria-hidden="true"
          />
        {/if}
      </div>
      {#if sig.title !== null}
        <span {lang} class={cn(MUTED_XS, hasDot && "pl-3.5")}>{sig.title}</span>
      {/if}
    {/snippet}
    {#if p.onOpenSpeakerMenu !== undefined}
      {const al = $derived(i18n.fmt(dt.reader.speakerMenu.ariaLabel, { name: sig.displayName }))}
      <button
        type="button"
        {...DLG_A}
        title={tip}
        aria-label={al}
        onclick={(e) => openSpkMenu(e.currentTarget, g, isPri, sig.displayName)}
        class={SPK_BTN}
      >
        {@render inner(true)}
      </button>
    {:else}
      <div class="flex min-w-0 flex-col leading-snug" title={tip}>
        {@render inner(false)}
      </div>
    {/if}
  {:else if !hideNarrator}
    <div class="ui-italic-note">{dt.reader.narratorLabel}</div>
  {/if}
{/snippet}
{#snippet moreBtn(line: Line)}
  {#if p.onOpenLineMenu !== undefined}
    <button
      type="button"
      {...DLG_A}
      aria-label={dt.reader.lineActions}
      title={dt.reader.lineActions}
      onclick={(e) => openLineMenu(e.currentTarget, line, e.detail === 0)}
      class={MORE_C}
    >
      <Ic.EllipsisVertical class="size-3.5" aria-hidden="true" />
    </button>
  {/if}
{/snippet}
{#snippet vBtn(vb: VoiceBtnItem)}
  <button
    type="button"
    {...vb.directRef === null ? DLG_A : {}}
    data-voice-playing={vb.playing ? "true" : undefined}
    data-voice-active={vb.playing || vb.paused ? "true" : undefined}
    data-voice-playable={vb.audioOn ? (vb.playable ? "true" : "false") : undefined}
    onpointerenter={(e) => e.pointerType === "mouse" && vb.menu.preview(e.currentTarget, vb.target)}
    onpointerleave={(e) => e.pointerType === "mouse" && vb.menu.scheduleClose(e.currentTarget)}
    onfocusin={(e) =>
      e.currentTarget.matches(":focus-visible") && vb.menu.preview(e.currentTarget, vb.target)
    }
    onfocusout={(e) => vb.menu.scheduleClose(e.currentTarget, e.relatedTarget)}
    onclick={(e) => handleVoiceClick(e.currentTarget, vb, e.detail === 0)}
    aria-label={vb.label}
    title={vb.title}
    class={vb.cls}
  >
    <vb.Icon class={vb.iCls} aria-hidden="true" />
  </button>
{/snippet}
{#snippet twinPill(tw: VoiceTwinsControl)}
  <div
    role="group"
    aria-label={vt.popoverTitle}
    data-voice-twins=""
    data-voice-playing={tw.playing ? "true" : undefined}
    data-voice-active={tw.playing || tw.paused ? "true" : undefined}
    onpointerenter={(e) => e.pointerType === "mouse" && tw.menu.preview(e.currentTarget, tw.target)}
    onpointerleave={(e) => e.pointerType === "mouse" && tw.menu.scheduleClose(e.currentTarget)}
    onfocusin={(e) =>
      e.target instanceof HTMLElement &&
      e.target.matches(":focus-visible") &&
      tw.menu.preview(e.currentTarget, tw.target)
    }
    onfocusout={(e) => {
      const rel = e.relatedTarget;
      if (rel instanceof Node && e.currentTarget.contains(rel)) return;
      tw.menu.scheduleClose(e.currentTarget, rel);
    }}
    class={tw.wrapCls}
  >
    <span class={tw.prefixCls} aria-hidden="true">
      <tw.Icon class={tw.iCls} />
    </span>
    {#each tw.items as item (item.key)}
      <button
        type="button"
        {...item.directRef === null ? DLG_A : {}}
        data-voice-playing={item.playing ? "true" : undefined}
        data-voice-active={item.playing || item.paused ? "true" : undefined}
        data-voice-playable={item.audioOn ? (item.playable ? "true" : "false") : undefined}
        onclick={(e) =>
          handleVoiceClick(e.currentTarget.parentElement ?? e.currentTarget, item, e.detail === 0)
        }
        aria-label={item.label}
        title={item.title}
        class={item.cls}
      >
        {item.pillLabel}
      </button>
    {/each}
  </div>
{/snippet}
{#snippet voiceCtrl(vc: VoiceColControl)}
  {#if vc.kind === "button"}
    {@render vBtn(vc.item)}
  {:else}
    {@render twinPill(vc)}
  {/if}
{/snippet}
{#snippet inlineChgBadges(badges: readonly ds.InlineChangeBadge[], cls?: string)}
  {#each badges as b (`${b.localePrefix ?? "all"}:${b.kind}`)}
    <span data-tone={b.tone} data-size="xs" class={cn("ui-badge", cls)}>
      {b.localePrefix ? `${b.localePrefix} ${i18n.t.common[b.kind]}` : i18n.t.common[b.kind]}
    </span>
  {/each}
{/snippet}
{#snippet lineBody(line: Line, isPri: boolean, badges: readonly ds.InlineChangeBadge[] = [])}
  {const src = $derived(isPri ? line : (line.secondary ?? null))}
  {const lang = $derived(isPri ? priLang : secLang)}
  {#if src !== null && (isPri || (src.text ?? "").length > 0)}
    {const chg = $derived(changes ? (src.change ?? null) : null)}
    {const text = $derived(src.text ?? "")}
    {const rubies = $derived(src.rubies ?? [])}
    {#if chg?.kind === "modified" && p.diffDisplayMode !== "latest" && (chg.diff?.length ?? 0) > 0}
      {#if badges.length > 0}
        <div class="flex items-start gap-1.5">
          <span class="inline-flex shrink-0 items-center gap-1 pt-0.5">
            {@render inlineChgBadges(badges)}
          </span>
          <div class="min-w-0 flex-1">
            <DiffView blocks={chg.diff!} {text} {rubies} oldRubies={chg.old_rubies} {lang} />
          </div>
        </div>
      {:else}
        <DiffView blocks={chg.diff!} {text} {rubies} oldRubies={chg.old_rubies} {lang} />
      {/if}
    {:else}
      <div {lang} class={cn("text-sm leading-relaxed", isPri && "text-foreground")}>
        {#if badges.length > 0}
          {@render inlineChgBadges(badges, "mr-1.5 align-middle")}
        {/if}<AnnotatedText {text} {rubies} />
      </div>
    {/if}
  {:else if sec !== null}
    <p class="ui-italic-note">
      {#if badges.length > 0}{@render inlineChgBadges(badges, "mr-1.5 align-middle")}{/if}{noSecT}
    </p>
  {/if}
{/snippet}
{#snippet edges(line: Line, hints: readonly Hint[], isPri: boolean, back = true)}
  {#if back && (line.back_edge_ids?.length ?? 0) > 0}
    <div class="ui-row-sm mt-1">
      {#each line.back_edge_ids ?? [] as tid (`b-${line.dialog_node_id}-${tid}`)}
        <button type="button" onclick={() => jump(tid)} class={BACK_C}>
          <Ic.Undo2 class="size-3" />{backLbl(tid)}
        </button>
      {/each}
    </div>
  {/if}
  {#if hints.length > 0}
    <div class="ui-row-sm mt-1">
      {#each hints as h (`e-${isPri ? "p" : "s"}-${h.targetNodeId}`)}
        <button type="button" onclick={() => jump(h.targetNodeId)} class={EXIT_C}>
          <Ic.CornerDownRight class="size-3 shrink-0" />
          <span lang={isPri ? priLang : secLang}>{exitLbl(h, isPri)}</span>
        </button>
      {/each}
    </div>
  {/if}
{/snippet}
{#snippet techIdsBar(line: Line, key: string)}
  {const voices = $derived(ds.orderVoiceRefs(line.voices))}
  <div class="mt-1.5 flex flex-col gap-1.5 border-t border-border-subtle/70 pt-1.5">
    <div class="ui-between">
      <div class="ui-row-sm min-w-0 gap-1">
        <code lang="en" class="archival-code py-0.5">#{line.dialog_node_id}</code>
        <code lang="en" class="archival-code py-0.5">{line.text_key}</code>
      </div>
      <div class="flex shrink-0 items-center gap-1.5">
        {@render dui.lineActions(actOpts(line))}
      </div>
    </div>
    {#if voices.length > 0}
      {const pfx = $derived(`voice:${cKey}:${line.dialog_node_id}`)}
      <VoiceRefsList {...vr} lineKey={key} {voices} copyIdPrefix={pfx} />
    {/if}
  </div>
{/snippet}
{#snippet lineItem(g: Group, line: Line, lIdx: number)}
  {#if lIdx > 0 && isDiv(line.dialog_node_id)}<hr class={HR_C} />{/if}
  {const st = $derived(lineState(g, line))}
  {const showC = $derived(!g.isChoice && changes)}
  {const allBadges = $derived(
    changes ? ds.resolveInlineChangeBadges(st.priChg, st.secChg, p.locale, sec) : [],
  )}
  {const priBadges = $derived(
    showC ? allBadges.filter((b) => b.localePrefix === null || b.localePrefix === p.locale) : [],
  )}
  {const secBadges = $derived(
    showC && sec !== null ? allBadges.filter((b) => b.localePrefix === sec) : [],
  )}
  {const priV = $derived(voiceColInfo(line, st.key, p.locale))}
  {const secV = $derived(sec !== null ? voiceColInfo(line, st.key, sec) : null)}
  <div
    id={p.duplicateNodeIds?.has(line.dialog_node_id) ? undefined : `node-${line.dialog_node_id}`}
    tabindex="-1"
    data-conv-key={cKey}
    data-node-id={String(line.dialog_node_id)}
    data-bilingual-row={hasSec ? line.seq_idx : undefined}
    data-pinned={st.pinned ? "true" : undefined}
    data-voice-playing={st.playing ? "true" : undefined}
    class={st.cls}
    style:--spot-color={st.spotColor}
  >
    {#if g.isChoice}
      {const [pT, iT] = $derived(CH_TONE[g.isPairedExit ? 1 : 0])}
      <div class="mb-1 flex flex-nowrap items-center justify-between gap-2">
        <div class="flex min-w-0 flex-wrap items-center gap-1.5">
          <Ic.CornerDownRight class={cn("size-3.5 shrink-0", iT)} />
          {#if st.spot}
            <span
              style:--dot-color={st.spotColor}
              class="inline-block size-2 shrink-0 rounded-full bg-[var(--dot-color)]"
              aria-hidden="true"
            ></span>
          {/if}
          <span class={cn("archival-pill bg-card font-medium", pT)}>{dt.reader.choiceBadge}</span>
          {@render inlineChgBadges(allBadges)}
        </div>
        {#if !p.showTechIds}
          <div class="flex shrink-0 items-center gap-0.5 sm:gap-1">
            {@render dui.lineActions(actOpts(line, "choice", false, "hidden sm:flex"))}
            {#if !hasSec && priV}{@render voiceCtrl(priV)}{/if}
            {@render moreBtn(line)}
          </div>
        {/if}
      </div>
    {/if}
    {#if sec !== null}
      <div class="flex flex-col gap-1 md:grid md:grid-cols-2 md:gap-0">
        <div class="ui-stack-xs min-w-0 md:pr-4">
          <div class="flex items-start justify-between gap-2">
            <div class="min-w-0 flex-1">{@render lineBody(line, true, priBadges)}</div>
            {#if !p.showTechIds && (priV !== null || !g.isChoice)}
              <div class={vCol(priV !== null, !g.isChoice)}>
                {#if priV}{@render voiceCtrl(priV)}{/if}
                {#if !g.isChoice}{@render moreBtn(line)}{/if}
              </div>
            {/if}
          </div>
          <div class="hidden md:block">{@render edges(line, g.exitHints, true)}</div>
        </div>
        <div class={SEC_CELL}>
          <div class="flex items-start justify-between gap-2">
            <div class="min-w-0 flex-1">{@render lineBody(line, false, secBadges)}</div>
            {#if secV}
              <div class="relative flex shrink-0 items-start gap-0.5">
                {#if !p.showTechIds && !g.isChoice}
                  {@render dui.lineActions(actOpts(line, "floating", true))}
                {/if}
                {@render voiceCtrl(secV)}
                {#if !g.isChoice && p.onOpenLineMenu !== undefined}
                  <span class="size-6 shrink-0 sm:hidden" aria-hidden="true"></span>
                {/if}
              </div>
            {/if}
          </div>
          {#if !p.showTechIds && !g.isChoice && !secV}
            {@render dui.lineActions(actOpts(line, "floating", false, "sm:-top-0.5 sm:right-0"))}
          {/if}
          <div class="hidden md:block">{@render edges(line, g.exitHints, false, false)}</div>
        </div>
        <div class="md:hidden">{@render edges(line, g.exitHints, true)}</div>
      </div>
    {:else}
      <div class="flex items-start gap-2">
        <div class="min-w-0 flex-1">
          {@render lineBody(line, true, priBadges)}
          {@render edges(line, g.exitHints, true)}
        </div>
        {#if !p.showTechIds && !g.isChoice}
          <div class={vCol(priV !== null, true)}>
            {#if priV}{@render dui.lineActions(actOpts(line, "floating", true))}{/if}
            {#if priV}{@render voiceCtrl(priV)}{/if}
            {@render moreBtn(line)}
          </div>
        {/if}
      </div>
    {/if}
    {#if p.showTechIds}
      {@render techIdsBar(line, st.key)}
    {:else if !g.isChoice && !hasSec && !priV}
      {@render dui.lineActions(actOpts(line, "floating", false))}
    {/if}
  </div>
{/snippet}
<article id={`conv-${cKey}`} tabindex="-1" data-conversation-key={cKey} class={ART_C}>
  {#if p.showConversationHeader || p.showTechIds}
    {const openLbl = $derived(dt.reader.openConversation)}
    <header
      class="flex flex-nowrap items-start justify-between gap-2 border-b border-border-subtle pb-2 text-xs text-muted-foreground"
    >
      <div class="ui-row min-w-0 flex-1 font-mono">
        {#if conv.talk_id != null}<span lang="en">talk:{conv.talk_id}</span>{/if}
        {#if conv.talk_type}<span lang="en" class="archival-code">{conv.talk_type}</span>{/if}
        <span lang="en" class="min-w-0 text-[11px] [overflow-wrap:anywhere] break-words opacity-80">
          {cKey}
        </span>
      </div>
      <AppLink href={convHref} aria-label={openLbl} title={openLbl} class={cn(OPEN_C, "shrink-0")}>
        <Ic.ArrowUpRight class="size-3.5" />
      </AppLink>
    </header>
  {/if}
  {#if ds.hasConversationMetaStrip(conv)}
    <div class="ui-row-sm border-b border-border-subtle/70 pb-2 text-xs">
      {#if origin}<span lang={origin.lang} class={origin.cls}>{origin.text}</span>{/if}
      {#each conds as [k, Icon, txt, href] (k)}
        {#if href}
          <AppLink {href} class="archival-pill bg-card py-0.5">
            <Icon class="size-3 shrink-0" />{txt}
          </AppLink>
        {:else}
          <span class="archival-pill py-0.5 tabular-nums">
            <Icon class="size-3 shrink-0" />{txt}
          </span>
        {/if}
      {/each}
    </div>
  {/if}
  <div {@attach attachBiRows} class="flex flex-col gap-3">
    {#each groups as g, gIdx (g.id)}
      {#if gIdx > 0 && isDiv(g.lines[0]?.dialog_node_id)}<hr class={HR_C} />{/if}
      <div class={grpCls(g.branchDepth)}>
        {#if !g.isChoice}
          {const priSig = $derived(speakerOf(g, true))}
          {const secSig = $derived(hasSec ? speakerOf(g, false) : null)}
          {const secSpk = $derived(secSig !== null)}
          {const inlineSpk = $derived(
            secSpk && priSig !== null && priSig.title === null && secSig!.title === null,
          )}
          {const priDot = $derived(
            spotC(g.speakerName) !== null || (hasCols && g.speakerName !== null),
          )}
          <div
            class={cn(
              "border-l-2 border-transparent px-2.5",
              hasSec &&
                (inlineSpk
                  ? "flex flex-wrap items-baseline gap-x-2 gap-y-0.5 md:grid md:grid-cols-2 md:gap-0"
                  : "flex flex-col gap-0.5 md:grid md:grid-cols-2 md:gap-0"),
            )}
          >
            <div class={priSpkC}>{@render spkBlk(g, true, secSpk)}</div>
            {#if inlineSpk}
              <span class="text-xs text-border md:hidden" aria-hidden="true">/</span>
            {/if}
            {#if hasSec}
              <div
                class={secSpk ? cn(SEC_SPK_C, !inlineSpk && priDot && "pl-3.5") : "hidden md:block"}
              >
                {#if secSpk}{@render spkBlk(g, false, true)}{/if}
              </div>
            {/if}
          </div>
        {/if}
        <div class={cn("flex flex-col", hasSec ? "gap-2.5 md:gap-1" : "gap-1")}>
          {#each g.lines as l, i (`${cKey}:${l.dialog_node_id}:${l.seq_idx}`)}
            {@render lineItem(g, l, i)}
          {/each}
        </div>
      </div>
    {/each}
  </div>
</article>
