<script lang="ts" module>
  import type { FlatScriptLine } from "@/lib/dialogue-script.ts";

  export type SpeakerToggleOrigin = "cast-sidebar" | "cast-drawer" | "inline-popover" | "chip";
  export type SpeakerMatchAnchor = { readonly convKey: string; readonly nodeId: number };
  export type SpeakerToggleTransition = {
    readonly nextSpeakers: readonly string[];
    readonly isFirstHighlight: boolean;
    readonly shouldAutoScroll: boolean;
    readonly shouldCloseMobileDrawer: boolean;
    readonly shouldSyncMatchToAnchor: boolean;
    readonly removedSpeaker: string | null;
  };
  export type ChangeJumpTarget =
    | { readonly kind: "line"; readonly convKey: string; readonly nodeId: number }
    | { readonly kind: "subtitle"; readonly domId: string };
  export type SpeakerChangeLandingTarget = {
    readonly matchIdx: number;
    readonly changeIdx: number | null;
    readonly match: FlatScriptLine;
  };
  export function resolveSpeakerToggleTransition(
    current: readonly string[],
    name: string,
    origin: SpeakerToggleOrigin,
  ): SpeakerToggleTransition {
    const rm = current.includes(name);
    const first = !rm && !current.length;
    return {
      nextSpeakers: rm ? current.filter((s) => s !== name) : [...current, name],
      isFirstHighlight: first,
      shouldAutoScroll: first && (origin === "cast-sidebar" || origin === "cast-drawer"),
      shouldCloseMobileDrawer: first && origin === "cast-drawer",
      shouldSyncMatchToAnchor: first && origin === "inline-popover",
      removedSpeaker: rm ? name : null,
    };
  }
  export function resolveSpeakerChangeLandingTarget(
    matches: readonly FlatScriptLine[],
    changes: readonly ChangeJumpTarget[],
  ): SpeakerChangeLandingTarget | null {
    if (!matches.length) return null;
    const ci = matches.findIndex((m) => m.changeKind !== null);
    const matchIdx = ci >= 0 ? ci : 0;
    const match = matches[matchIdx]!;
    const fi =
      ci >= 0
        ? changes.findIndex(
            (t) => t.kind === "line" && t.convKey === match.convKey && t.nodeId === match.nodeId,
          )
        : -1;
    return { matchIdx, changeIdx: fi >= 0 ? fi : null, match };
  }
  export const resolveSpeakerMatchIndex = (
    ms: readonly Pick<FlatScriptLine, "convKey" | "nodeId">[],
    a: SpeakerMatchAnchor | null | undefined,
  ): number =>
    a
      ? Math.max(
          0,
          ms.findIndex((m) => m.convKey === a.convKey && m.nodeId === a.nodeId),
        )
      : 0;
</script>

<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import Film from "@lucide/svelte/icons/film";
  import PanelRightOpen from "@lucide/svelte/icons/panel-right-open";
  import { onDestroy, tick, untrack } from "svelte";
  import type { Attachment } from "svelte/attachments";

  import AppShell from "@/components/AppShell.svelte";
  import BoundedNavPanel from "@/components/dialogue/BoundedNavPanel.svelte";
  import * as dui from "@/components/dialogue/dialogue-ui.svelte";
  import LineActionPopover from "@/components/dialogue/LineActionPopover.svelte";
  import PlayscriptConversation from "@/components/dialogue/PlayscriptConversation.svelte";
  import RedactedTalksSection from "@/components/dialogue/RedactedTalksSection.svelte";
  import SpeakerActionPopover from "@/components/dialogue/SpeakerActionPopover.svelte";
  import VerticalMinimap from "@/components/dialogue/VerticalMinimap.svelte";
  import VoiceRefsList, {
    type VoiceMenuController,
  } from "@/components/dialogue/VoiceRefsList.svelte";
  import DiffView from "@/components/search/DiffView.svelte";
  import PaginationBar from "@/components/search/PaginationBar.svelte";
  import * as sh from "@/components/shared";
  import * as Ic from "@/components/shared/icons.ts";
  import type * as T from "@/generated/types";
  import * as ds from "@/lib/dialogue-script.ts";
  import * as du from "@/lib/dialogue-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import * as su from "@/lib/search-url.ts";
  import type { DiffBlock } from "@/lib/text-render.ts";
  import { ClipboardCopy, SpotlightStepper } from "@/lib/ui.svelte.ts";
  import { cn } from "@/lib/utils.ts";
  import { VoiceAudioController } from "@/lib/voice-audio.svelte.ts";

  type HlSrc = "hash" | "speaker" | "change" | "jump" | null;
  type Hl =
    | { kind: "line"; key: string; speaker: string | null; source: HlSrc }
    | { kind: "redacted"; key: string; cueKey: string | null; source: HlSrc }
    | { kind: "subtitle"; domId: string; source: HlSrc }
    | null;
  type ScrollOpts = {
    highlight?: boolean;
    focus?: boolean;
    source?: HlSrc;
    speakerName?: string | null;
    cueKey?: string | null;
    autoOpen?: boolean;
  };
  type NavOver = Partial<{
    locale: su.Locale;
    secondaryLocale: su.Locale | null;
    view: du.DialogueCollectionView;
    changes: boolean;
    speaker: string | null;
    node: number | null;
    page: number;
  }>;

  const loadKeyHistoryDrawer = () => import("@/components/search/KeyHistoryDrawer.svelte");
  type KeyHistoryDrawerComp = Awaited<ReturnType<typeof loadKeyHistoryDrawer>>["default"];

  const BTN_XS = {
    type: "button" as const,
    "data-size": "xs" as const,
    class: "ui-btn px-2 text-xs",
  };
  const ACT_LINK = "archival-action h-auto px-2 py-1";
  const DESC_P = "max-w-3xl text-xs leading-relaxed text-muted-foreground";
  const SUB_BASE =
    "ui-scroll-target ui-stack-sm rounded-xl border bg-surface-subtle/80 p-3.5 transition-colors";
  const POOL_TAB =
    "inline-flex min-h-9 flex-wrap items-center justify-center gap-x-1.5 gap-y-0.5 rounded-md px-2.5 py-1 text-center text-xs transition-colors sm:min-h-7 sm:flex-nowrap sm:px-3";
  const POP_ROW =
    "ui-row-btn justify-start border-0 px-2 font-medium text-foreground hover:bg-accent hover:text-accent-foreground";
  const { count: cnt, fmt, num } = i18n;

  let p: T.DialogueCollectionPageProps = $props();
  const q = $derived(p.state);
  const d = $derived(p.detail);
  const col = $derived(d.collection);
  const cid = $derived(col.collection_id);
  const dt = $derived(i18n.t.dialogue);
  const rt = $derived(dt.reader);
  const rdt = $derived(dt.redacted);
  const bt = $derived(dt.browse);
  const cm = $derived(i18n.t.common);
  const [ch, loc, secLoc] = $derived([q.channel, q.locale, q.secondary_locale]);
  const counterpart = $derived<su.Locale>(loc === "CHS" ? "EN" : "CHS");
  const priLang = $derived(dui.localeToHtmlLang(loc));
  const secLang = $derived(secLoc ? dui.localeToHtmlLang(secLoc) : "en");
  const redLines = $derived(col.redacted_line_count ?? 0);
  const view = $derived<du.DialogueCollectionView>(
    !d.is_bounded && q.view === "redacted" && redLines > 0 ? "redacted" : "conversations",
  );
  const cues = $derived(d.redacted_voice_cues ?? []);
  const isFullRed = $derived(redLines > 0 && (col.line_count ?? 0) === 0);
  const hasCues = $derived(d.is_bounded && cues.length > 0);
  const isRedVoice = $derived(hasCues && isFullRed);
  const speakers = $derived(d.speakers ?? []);
  const qCont = $derived(p.bounded_content?.content_kind === "quest" ? p.bounded_content : null);
  const fCont = $derived(
    p.bounded_content && p.bounded_content.content_kind !== "quest" ? p.bounded_content : null,
  );
  const scopeKey = $derived(`${ch}:${cid}:${loc}`);
  const changesKey = $derived(`${ch}:${cid}:${q.changes}`);
  const poolKey = $derived(`${ch}:${cid}:${view}:${q.page}`);

  let showTechIds = $state(false);
  let secondaryLoading = $state(false);
  let descExpanded = $derived.by(() => (void scopeKey, false));
  let descClamped = $state(false);
  let diffMode = $state<sh.DiffViewMode>("diff");
  let deskOpen = $derived(secLoc === null);
  let mobOpen = $state(false);
  let mobileStepKind = $state<"speaker" | "cue" | "change">("speaker");
  let stickyOffsetPx = $state(0);
  const spStep = $derived.by(
    () => (void scopeKey, new SpotlightStepper<string>(q.speaker ? [q.speaker] : [])),
  );
  const cueStep = $derived.by(() => {
    void `${ch}:${cid}`;
    const res = ds.resolveVoiceCueParam(
      untrack(() => cues),
      q.cue ?? null,
    );
    return new SpotlightStepper<string>(res !== null ? [res] : []);
  });
  const chgStep = $derived.by(() => (void changesKey, new SpotlightStepper<string>()));
  let filterMatch = $derived.by(() => (void scopeKey, false));
  let filterChg = $derived.by(() => (void changesKey, false));
  let hl = $derived.by<Hl>(() => (void scopeKey, null));
  let historyTarget = $state<sh.HistoryTarget | null>(null);
  let HistoryDrawerComp = $state.raw<KeyHistoryDrawerComp | null>(null);
  let historyLoading: Promise<void> | null = null;
  let liveAnn = $state("");
  let poolJumpInput = $derived(q.node !== null ? String(q.node) : "");
  let poolJumpErr = $derived.by<string | null>(() => (void `${ch}:${cid}:${q.node}`, null));
  let activeCueKey = $derived.by<string | null>(() => (void poolKey, null));
  let scriptEl = $state<HTMLElement | null>(null);
  let speakerPop = $state<SpeakerActionPopover | null>(null);
  let linePop = $state<LineActionPopover | null>(null);
  let voicePop = $state<VoiceRefsList | null>(null);
  let headerToolsPop = $state<sh.AnchoredPopover<"tools"> | undefined>();
  let stickyToolsPop = $state<sh.AnchoredPopover<"bounded" | "pool"> | undefined>();
  let [scrollOp, spotOp] = [0, 0];
  let lastLandKey: string | null = null;
  let lastVoiceKey: string | null = null;
  let destroyed = false;

  function openHistory(target: sh.HistoryTarget): void {
    historyTarget = target;
    if (!HistoryDrawerComp && !historyLoading) {
      historyLoading = loadKeyHistoryDrawer()
        .then((m) => {
          if (!destroyed) HistoryDrawerComp = m.default;
        })
        .catch(() => {
          historyLoading = null;
        });
    }
  }
  const measureDesc: Attachment<HTMLElement> = (node) => {
    const check = () => {
      if (!descExpanded) descClamped = node.scrollHeight > node.clientHeight + 1;
    };
    check();
    const ro = typeof ResizeObserver !== "undefined" ? new ResizeObserver(check) : null;
    ro?.observe(node);
    return () => ro?.disconnect();
  };
  const observeSticky: Attachment<HTMLElement> = (node) => {
    const sync = () => {
      const h = Math.round(node.getBoundingClientRect().height);
      stickyOffsetPx = h;
      if (typeof document !== "undefined") {
        document.documentElement.style.setProperty("--dialogue-sticky-offset", `${h}px`);
      }
    };
    sync();
    const ro = typeof ResizeObserver !== "undefined" ? new ResizeObserver(sync) : null;
    ro?.observe(node);
    return () => {
      ro?.disconnect();
      stickyOffsetPx = 0;
      if (typeof document !== "undefined") {
        document.documentElement.style.removeProperty("--dialogue-sticky-offset");
      }
    };
  };

  const clip = new ClipboardCopy();
  const voicePlayer = new VoiceAudioController({
    getVoiceConfig: () => p.voice_config ?? null,
    getVoiceAudio: () => p.voice_audio ?? {},
  });
  const voiceProps = $derived({
    voiceConfig: p.voice_config ?? null,
    voiceAudio: p.voice_audio ?? {},
    voicePlayer,
  });
  const panelProps = $derived({
    desktopOpen: deskOpen,
    mobileOpen: mobOpen,
    onCloseDesktop: () => (deskOpen = false),
    onCloseMobile: () => (mobOpen = false),
  });
  const voiceMenu: VoiceMenuController = {
    open: (t, target, kb) => voicePop?.open(t, target, kb),
    pinOpen: (t, target, kb) => voicePop?.pinOpen(t, target, kb),
    preview: (t, target) => voicePop?.preview(t, target),
    scheduleClose: (t, rel) => voicePop?.scheduleClose(t, rel),
    close: (rf) => voicePop?.close(rf),
  };
  $effect(() => {
    const k = `${poolKey}:${loc}:${d.is_bounded ? "" : q.changes}:${q.node ?? ""}:${d.is_bounded ? "" : (q.speaker ?? "")}`;
    if (lastVoiceKey !== null && lastVoiceKey !== k) {
      voicePlayer.stop();
      voicePop?.close(false);
    }
    lastVoiceKey = k;
  });
  $effect(() => {
    const allowed: readonly su.Locale[] = secLoc ? [loc, secLoc] : [loc];
    void showTechIds;
    untrack(() => {
      voicePlayer.stopIfLocaleNot(allowed);
      voicePop?.close(false);
    });
  });
  onDestroy(() => ((destroyed = true), voicePlayer.dispose(), clip.dispose()));

  const colUrl = (opts: Parameters<typeof du.buildDialogueCollectionUrl>[1] = {}, id = cid) =>
    du.buildDialogueCollectionUrl(id, {
      channel: ch,
      locale: loc,
      secondaryLocale: secLoc,
      ...opts,
    });
  const poolUrl = (opts: Parameters<typeof du.buildDialogueCollectionUrl>[1] = {}) =>
    colUrl({ limit: q.limit, ...opts });
  const searchHref = (extra: Partial<Parameters<typeof su.createDefaultSearchState>[0]>) =>
    su.buildTextSearchUrl(su.createDefaultSearchState({ channel: ch, locale: loc, ...extra }));
  const copyAbs = (id: string, rel: string) =>
    void clip.copy(
      id,
      typeof window !== "undefined" ? new URL(rel, window.location.origin).toString() : rel,
    );
  const displayTitle = $derived(du.getCollectionDisplayTitle(col, i18n.t));
  const pageReset = $derived(
    du.shouldResetPoolPageOnViewSwitch(d.is_bounded, view === "conversations" && q.changes, q.node)
      ? { page: 1 }
      : {},
  );
  const anyFilter = $derived(filterMatch || filterChg);
  const fmtChg = (tone: "add" | "mod", n: number, pre = "") => ({
    tone,
    text: `${pre}${cnt(tone === "add" ? i18n.t.changelog.dialogue.addedLinesShort : i18n.t.changelog.dialogue.modifiedLinesShort, n)}`,
  });
  const chgBadges = (isPool: boolean) => {
    if (!isPool)
      return flat ? [fmtChg("add", flat.addedCount), fmtChg("mod", flat.modifiedCount)] : [];
    const pre = secLoc ? `${secLoc} ` : "";
    const addRow =
      (d.changelog_new_line_count ?? 0) > 0
        ? (["add", d.changelog_new_line_count, ""] as const)
        : (["add", secLoc ? d.secondary_changelog_new_line_count : 0, pre] as const);
    return [
      addRow,
      ["mod", d.changelog_modified_line_count, ""] as const,
      ["mod", secLoc ? d.secondary_changelog_modified_line_count : 0, pre] as const,
    ]
      .filter(([, n]) => (n ?? 0) > 0)
      .map(([t, n, pr]) => fmtChg(t, n!, pr));
  };
  const counterSum = $derived(
    (
      [
        ["add", d.counterpart_changelog_new_line_count],
        ["mod", d.counterpart_changelog_modified_line_count],
      ] as const
    )
      .filter(([, n]) => (n ?? 0) > 0)
      .map(([t, n]) => fmtChg(t, n!).text)
      .join(" · "),
  );

  const flat = $derived(p.bounded_content ? ds.flattenBoundedScript(p.bounded_content) : null);
  const flatRed = $derived(
    p.bounded_content && redLines > 0
      ? ds.flattenRedactedScript(p.bounded_content, flat?.steps ?? [])
      : null,
  );
  const allRed = $derived(
    qCont
      ? [
          ...(flat?.steps ?? []).flatMap((s) => s.redactedTalks),
          ...(qCont.unattached_redacted_talks ?? []),
        ]
      : (fCont?.redacted_talks ?? []),
  );
  const redSig = $derived(allRed.map((t) => t.redacted_talk_id).join(","));
  let openRedIds = $derived.by(
    () => (
      void redSig,
      untrack(() =>
        allRed
          .filter((t) =>
            ds.shouldInitiallyExpandRedactedTalk(
              t,
              allRed.length,
              ds.DEFAULT_REDACTED_AUTO_EXPAND_LIMIT,
            ),
          )
          .map((t) => t.redacted_talk_id),
      )
    ),
  );
  const openRedSet = $derived(new Set(openRedIds));
  const cueLabels = $derived(
    new Map(cues.map((c) => [ds.voiceCueKey(c), ds.formatVoiceCueLabel(c)] as const)),
  );
  const cueColors = $derived(ds.assignVoiceCueColors(cues, cueStep.selected, cueStep.hovered));
  const spColors = $derived(ds.assignSpeakerColors(speakers, spStep.selected, spStep.hovered));
  const subOk = (sub: T.SubtitleView) =>
    !(filterMatch && spStep.active) &&
    (!filterChg || !q.changes || ds.resolveSubtitleChangeKind(sub) !== null);
  const talks = $derived(
    !isRedVoice && anyFilter
      ? []
      : allRed.filter(
          (t) =>
            !isRedVoice ||
            !filterMatch ||
            !cueStep.active ||
            ds.redactedTalkMatchesAnyVoiceCue(t, cueStep.selectedSet),
        ),
  );
  const redIds = $derived(new Set(talks.map((t) => t.redacted_talk_id)));
  const openRedCnt = $derived(talks.filter((t) => openRedSet.has(t.redacted_talk_id)).length);
  const allRedOpen = $derived(talks.length > 0 && openRedCnt === talks.length);
  const redLinesVis = $derived(
    flatRed ? flatRed.lines.filter((l) => redIds.has(l.redactedTalkId)) : [],
  );
  const cueMatches = $derived(
    cueStep.active ? redLinesVis.filter((l) => l.cueKeys.some((k) => cueStep.has(k))) : [],
  );
  const redOk = (ts: readonly T.RedactedTalkView[]) =>
    isRedVoice ? ts.filter((t) => redIds.has(t.redacted_talk_id)) : !anyFilter ? ts : [];
  const steps = $derived(flat?.steps ?? []);
  const visConvKeys = $derived.by(() => {
    const all = qCont
      ? [...steps.flatMap((s) => s.conversations), ...(qCont.unattached_conversations ?? [])]
      : (fCont?.conversations ?? []);
    return new Set(
      all
        .filter((c) => {
          const ls = c.lines ?? [];
          return (
            (!filterMatch ||
              !spStep.active ||
              ls.some((l) => l.speaker_name != null && spStep.has(l.speaker_name))) &&
            (!filterChg || !q.changes || ls.some((l) => ds.resolveLineChangeKind(l) !== null))
          );
        })
        .map((c) => c.conversation_key),
    );
  });
  const convOk = (cs?: readonly T.ConversationView[]) =>
    (cs ?? []).filter((c) => visConvKeys.has(c.conversation_key));
  const visLines = $derived(flat ? flat.lines.filter((i) => visConvKeys.has(i.convKey)) : []);
  const visSpMatches = $derived(
    spStep.active
      ? visLines.filter((i) => i.line.speaker_name != null && spStep.has(i.line.speaker_name))
      : [],
  );
  const visChgTargets = $derived<readonly ChangeJumpTarget[]>(
    !q.changes
      ? []
      : [
          ...visLines
            .filter((i) => i.changeKind !== null)
            .map((i) => ({ kind: "line" as const, convKey: i.convKey, nodeId: i.nodeId })),
          ...(!(filterMatch && spStep.active)
            ? (flat?.changedSubtitles ?? []).map((s) => ({
                kind: "subtitle" as const,
                domId: s.domId,
              }))
            : []),
        ],
  );
  const uConvs = $derived(convOk(qCont?.unattached_conversations));
  const uLines = $derived(uConvs.reduce((a, c) => a + (c.lines?.length ?? c.line_count ?? 0), 0));
  const uSubs = $derived((qCont?.unattached_subtitles ?? []).filter(subOk));
  const uRed = $derived(redOk(qCont?.unattached_redacted_talks ?? []));
  const fConvs = $derived(convOk(fCont?.conversations));
  const fRed = $derived(redOk(fCont?.redacted_talks ?? []));
  const isBoundedEmpty = $derived(
    !isFullRed &&
      (!p.bounded_content ||
        (qCont
          ? !steps.some((st) =>
              !st.hasContent
                ? !anyFilter
                : st.conversations.some((c) => visConvKeys.has(c.conversation_key)) ||
                  st.subtitles.some(subOk) ||
                  redOk(st.redactedTalks).length > 0,
            ) &&
            !uConvs.length &&
            !uSubs.length &&
            !uRed.length
          : !fConvs.length && !fRed.length)),
  );
  const minimapLines = $derived<readonly ds.MinimapLineEntry[]>(
    isRedVoice ? redLinesVis : visLines,
  );
  const minimapModel = $derived(
    isRedVoice
      ? ds.buildRedactedMinimapModel(redLinesVis, cueColors, cueStep.selectedSet, cueStep.hovered)
      : ds.buildMinimapModel(visLines, spColors, spStep.selectedSet, spStep.hovered, q.changes),
  );
  const hasCueSpot = $derived(hasCues && cueStep.active);
  const hasSpSpot = $derived(spStep.active);
  const hasActiveBar = $derived(hasCueSpot || hasSpSpot || q.changes);
  const showMobileMinimap = $derived(
    minimapLines.length > 0 &&
      (hasSpSpot || hasCueSpot || (q.changes && minimapModel.changeTicks.length > 0)),
  );
  const activeMobStep = $derived<"speaker" | "cue" | "change">(
    mobileStepKind === "cue" && hasCueSpot
      ? "cue"
      : mobileStepKind === "speaker" && hasSpSpot
        ? "speaker"
        : mobileStepKind === "change" && q.changes
          ? "change"
          : hasSpSpot
            ? "speaker"
            : hasCueSpot
              ? "cue"
              : "change",
  );
  const mobStepState = $derived.by(() => {
    if (activeMobStep === "cue") {
      const total = cueMatches.length;
      return { idx: cueStep.safeIndex(total), total };
    }
    if (activeMobStep === "speaker") {
      const total = visSpMatches.length;
      return { idx: spStep.safeIndex(total), total };
    }
    const total = visChgTargets.length;
    return { idx: chgStep.safeIndex(total), total };
  });
  const effHl = $derived.by(() => {
    const [h, okChg] = [hl, hl?.source !== "change" || q.changes];
    return {
      lineKey:
        h?.kind === "line" &&
        okChg &&
        (h.source !== "speaker" || (spStep.active && (h.speaker === null || spStep.has(h.speaker))))
          ? h.key
          : null,
      redactedKey:
        h?.kind === "redacted" &&
        (h.source !== "speaker" || (cueStep.active && (h.cueKey === null || cueStep.has(h.cueKey))))
          ? h.key
          : null,
      subtitleId: h?.kind === "subtitle" && okChg ? h.domId : null,
    };
  });
  const targetVisIdx = $derived.by(() => {
    const i = isRedVoice
      ? effHl.redactedKey
        ? redLinesVis.findIndex((x) => x.domKey === effHl.redactedKey)
        : -1
      : effHl.lineKey
        ? visLines.findIndex((x) => `${x.convKey}#${x.nodeId}` === effHl.lineKey)
        : -1;
    return i >= 0 ? i : null;
  });
  const hasBoundedNav = $derived(
    speakers.length > 0 ||
      isRedVoice ||
      (flat?.outline.length ?? 0) > 0 ||
      flat?.unattachedSummary != null,
  );
  const navPanelLabel = $derived(
    isRedVoice
      ? cnt(rt.navPanelOpenVoiceCues, cues.length)
      : sh.parenCount(rt.navPanelAriaLabel, d.speaker_count ?? speakers.length),
  );
  const poolConvs = $derived(
    p.pool_window ? (p.pool_window.conversations ?? []) : (p.pool_page?.conversations ?? []),
  );
  const poolSpeaker = $derived(
    !d.is_bounded && view === "conversations" && p.pool_window === null
      ? (p.pool_page?.speaker_name ?? q.speaker)
      : null,
  );
  const poolSelList = $derived(poolSpeaker !== null ? [poolSpeaker] : []);
  const poolSelSet = $derived(new Set(poolSelList));
  const poolSpColors = $derived(ds.assignSpeakerColors([], poolSelList));
  const activeCue = $derived(
    activeCueKey ? (cues.find((c) => ds.voiceCueKey(c) === activeCueKey) ?? null) : null,
  );
  const visPoolRed = $derived(
    activeCue
      ? (p.redacted_page?.talks ?? []).filter((t) => ds.redactedTalkMatchesVoiceCue(t, activeCue))
      : (p.redacted_page?.talks ?? []),
  );
  const poolDupes = $derived(ds.findDuplicateConversationNodeIds(poolConvs));
  const poolEmpty = $derived.by(() => {
    const outTitle = fmt(cm.pageOutOfRange, { page: num(q.page) });
    if (view === "redacted") {
      const rp = p.redacted_page;
      if (rp && !rp.talks?.length && rp.total_talks > 0 && q.page > 1)
        return {
          title: outTitle,
          message: cnt(rdt.poolRedactedHeading, rp.total_talks),
          actionLabel: cm.backToFirstPage,
          actionHref: poolUrl({ view: "redacted", page: 1 }),
        };
      if (!rp?.talks?.length)
        return {
          message: rdt.poolRedactedEmpty,
          actionLabel: rdt.backToConversations,
          actionHref: poolUrl(),
        };
      return activeCue && !visPoolRed.length
        ? {
            message: cm.emptyFiltered,
            actionLabel: rdt.clearCueFilter,
            onAction: () => (activeCueKey = null),
          }
        : null;
    }
    const st = du.resolvePoolEmptyState({
      visibleConversations: poolConvs.length,
      poolPage: p.pool_page,
      hasPoolWindow: p.pool_window !== null,
      changes: q.changes,
      speaker: poolSpeaker,
      page: q.page,
    });
    if (st === "non_empty") return null;
    if (st === "no_changes") return "no_changes" as const;
    if (st === "no_speaker_changes" && poolSpeaker)
      return {
        message: fmt(rt.poolSpeakerChangesEmpty, { speaker: poolSpeaker }),
        actionLabel: rt.clearSpeakerFilter,
        onAction: () => clearPoolSpeaker(),
      };
    if (st === "no_speaker" && poolSpeaker)
      return {
        message: fmt(rt.poolSpeakerEmpty, { speaker: poolSpeaker }),
        actionLabel: rt.clearSpeakerFilter,
        onAction: () => clearPoolSpeaker(),
      };
    if (st === "out_of_range" && p.pool_page)
      return {
        title: outTitle,
        message: fmt(cm.viewHasTotal, {
          items: cnt(bt.conversationsCount, p.pool_page.total_conversations),
        }),
        actionLabel: cm.backToFirstPage,
        actionHref: poolUrl({ changes: q.changes, speaker: poolSpeaker, page: 1 }),
      };
    return isFullRed ? ("hidden" as const) : { message: rt.noDialogueContent };
  });
  const poolErr = $derived(
    poolJumpErr ??
      (p.error !== null && !d.is_bounded && q.node !== null && p.pool_window === null
        ? fmt(rt.poolNodeNotFound, { node: q.node })
        : p.error),
  );
  const crumbItems = $derived.by<readonly sh.BreadcrumbItem[]>(() => {
    const root: sh.BreadcrumbItem = {
      label: i18n.t.nav.dialogue,
      href: du.buildDialogueIndexUrl({ channel: ch, locale: loc }),
    };
    if (d.chapter) {
      const prim =
        dui.buildChapterLabel(d.chapter.num, d.chapter.title) ||
        fmt(bt.untitledChapter, { id: d.chapter.chapter_id });
      const sec = secLoc
        ? dui.buildChapterLabel(d.secondary_chapter_num, d.secondary_chapter_title)
        : "";
      return [
        root,
        {
          label: sec ? `${prim} / ${sec}` : prim,
          href: du.buildDialogueChapterUrl(d.chapter.chapter_id, loc, ch),
          lang: !sec && (d.chapter.title || d.chapter.num) ? priLang : undefined,
        },
      ];
    }
    const { tab, sub } = du.getParentTabForCollection(cid, col.kind);
    return [
      root,
      {
        label: d.is_bounded ? du.getCollectionKindLabel(col.kind, i18n.t) : dt.tabs.pools,
        href: du.buildDialogueIndexUrl({ channel: ch, tab, sub, locale: loc }),
      },
    ];
  });
  const adjNav = $derived.by(() => {
    const src = d.chapter?.prev_quest_id || d.chapter?.next_quest_id ? d.chapter : d.series_ref;
    if (!src || (!src.prev_quest_id && !src.next_quest_id)) return null;
    const sr = src === d.series_ref ? d.series_ref : null;
    return {
      prevId: src.prev_quest_id ?? null,
      nextId: src.next_quest_id ?? null,
      seriesId: sr?.series_id ?? null,
      counter: sr ? `${(sr.seq_idx ?? 0) + 1} / ${sr.quest_count ?? 0}` : null,
    };
  });
  function poolStepHref(dir: "earlier" | "later"): string | null {
    const [w, prev] = [p.pool_window, dir === "earlier"];
    if (!w || (prev ? w.start_seq_idx <= 0 : w.end_seq_idx + 1 >= w.total_conversations))
      return null;
    const edge =
      col.kind !== "talk_type" && q.radius > 0
        ? (prev ? w.conversations?.[0] : w.conversations?.at(-1))?.lines?.[0]
        : null;
    return edge
      ? colUrl({
          changes: q.changes,
          node: edge.dialog_node_id,
          radius: q.radius,
          hash: `node-${edge.dialog_node_id}`,
        })
      : poolUrl({
          changes: q.changes,
          page: Math.floor((prev ? w.start_seq_idx - 1 : w.end_seq_idx + 1) / q.limit) + 1,
        });
  }
  const clearHl = (exp?: HlSrc) => {
    if (exp === undefined || hl?.source === exp) hl = null;
  };
  const clearSpot = (kind: "speaker" | "cue") => (
    (spotOp += 1),
    (kind === "speaker" ? spStep : cueStep).clear(),
    (filterMatch = false),
    clearHl("speaker")
  );
  const toggleRed = (id: number, open: boolean) => {
    if (openRedSet.has(id) !== open)
      openRedIds = open ? [...openRedIds, id] : openRedIds.filter((x) => x !== id);
  };
  const toggleAllRed = () => {
    const ids = talks.map((t) => t.redacted_talk_id);
    openRedIds = allRedOpen
      ? openRedIds.filter((x) => !new Set(ids).has(x))
      : [...new Set([...openRedIds, ...ids])];
  };
  const setHl = (next: Hl, nodeId?: number) => {
    hl = next;
    if (nodeId !== undefined) liveAnn = fmt(rt.targetNodeHighlighted, { node: nodeId });
  };
  async function scrollTo(
    find: () => HTMLElement | null,
    o: {
      block?: "center" | "start";
      focus?: boolean;
      unfilter?: boolean | "if-missing";
      openRedId?: number;
      waitTick?: boolean;
      onFound?: (el: HTMLElement) => void;
    } = {},
  ): Promise<boolean> {
    const op = ++scrollOp;
    let needTick = o.waitTick ?? false;
    if (o.unfilter === true && anyFilter) [filterMatch, filterChg, needTick] = [false, false, true];
    if (o.openRedId !== undefined && !openRedSet.has(o.openRedId)) {
      openRedIds = [...openRedIds, o.openRedId];
      needTick = true;
    }
    if (needTick) await tick();
    if (typeof document === "undefined" || op !== scrollOp) return false;
    let el = find();
    if (!el && o.unfilter === "if-missing" && anyFilter) {
      filterMatch = filterChg = false;
      await tick();
      if (op !== scrollOp) return false;
      el = find();
    }
    if (!el) return false;
    o.onFound?.(el);
    await ds.scrollElementIntoViewAsync(el, { behavior: "smooth", block: o.block ?? "center" });
    if (op !== scrollOp) return false;
    if (o.focus) el.focus({ preventScroll: true });
    return true;
  }
  const scrollRedLine = (l: ds.FlatRedactedLine, o: ScrollOpts = {}) => {
    const auto = o.autoOpen ?? true;
    const sel =
      auto || openRedSet.has(l.redactedTalkId)
        ? `[data-redacted-dom-key="${CSS.escape(l.domKey)}"]`
        : `[data-redacted-talk-details="${l.redactedTalkId}"]`;
    return scrollTo(() => (scriptEl ?? document).querySelector<HTMLElement>(sel), {
      focus: o.focus,
      unfilter: !redIds.has(l.redactedTalkId),
      openRedId: auto ? l.redactedTalkId : undefined,
      onFound: () =>
        (o.highlight ?? true) &&
        setHl(
          {
            kind: "redacted",
            key: l.domKey,
            cueKey: o.cueKey ?? l.primaryCueKey,
            source: o.source ?? null,
          },
          l.nodeId,
        ),
    });
  };
  const scrollLine = (ck: string | null, nid: number, o: ScrollOpts = {}) =>
    scrollTo(
      () => {
        const r: HTMLElement | Document = scriptEl ?? document;
        return (
          (ck
            ? r.querySelector<HTMLElement>(
                `[data-conv-key="${CSS.escape(ck)}"][data-node-id="${nid}"]`,
              )
            : null) ?? r.querySelector<HTMLElement>(`[data-node-id="${nid}"]`)
        );
      },
      {
        focus: o.focus,
        unfilter:
          d.is_bounded && !visLines.some((i) => i.nodeId === nid && (!ck || i.convKey === ck)),
        onFound: (el) => {
          const k = el.dataset.convKey ?? ck;
          if ((o.highlight ?? true) && k)
            setHl(
              {
                kind: "line",
                key: `${k}#${nid}`,
                speaker: o.speakerName ?? null,
                source: o.source ?? null,
              },
              nid,
            );
        },
      },
    );
  const scrollSub = (domId: string, source: HlSrc = "hash") =>
    scrollTo(() => document.getElementById(domId), {
      focus: true,
      onFound: () => setHl({ kind: "subtitle", domId, source }),
    });
  const scrollAnchor = (id: string) =>
    scrollTo(() => document.getElementById(id), {
      block: "start",
      focus: true,
      unfilter: "if-missing",
      waitTick: true,
    });
  const scrollSubquest = (id: number) => {
    const tid = flat?.subquestIdToAnchorId.get(id);
    return tid === undefined ? Promise.resolve(false) : scrollAnchor(`subquest-${tid}`);
  };
  const jumpSp = (it: FlatScriptLine, fb?: string | null) =>
    scrollLine(it.convKey, it.nodeId, {
      source: "speaker",
      speakerName: it.line.speaker_name ?? fb ?? null,
    });
  const jumpCue = (it: ds.FlatRedactedLine, key?: string) =>
    scrollRedLine(it, {
      source: "speaker",
      cueKey: key ?? it.cueKeys.find((k) => cueStep.has(k)) ?? it.primaryCueKey,
    });
  const jumpChg = (t: ChangeJumpTarget) =>
    t.kind === "line"
      ? scrollLine(t.convKey, t.nodeId, { source: "change" })
      : scrollSub(t.domId, "change");
  async function applyHash(): Promise<boolean> {
    if (destroyed || typeof window === "undefined") return false;
    const raw = window.location.hash.replace(/^#/, "");
    const intAfter = (pfx: string) =>
      raw.startsWith(pfx) ? Number.parseInt(raw.slice(pfx.length), 10) : Number.NaN;
    if (raw === "unattached-conversations") return scrollAnchor(raw);
    if (raw.startsWith("subtitle-")) return (await scrollSub(raw, "hash"), true);
    const sq = intAfter("subquest-");
    if (!Number.isNaN(sq)) return scrollSubquest(sq);
    const nd = intAfter("node-");
    if (Number.isNaN(nd)) return false;
    const ck =
      p.pool_window && nd === p.pool_window.target_dialog_node_id
        ? p.pool_window.target_conversation_key
        : du.resolveFullConvKey(cid, q.conv);
    await scrollLine(ck, nd, { focus: true, source: "hash" });
    return true;
  }
  const runLanding: Attachment<HTMLElement> = (node) => {
    scriptEl = node;
    const key = [
      ch,
      cid,
      view,
      q.changes,
      q.speaker ?? "",
      q.conv ?? "",
      q.node ?? "",
      q.cue ?? "",
    ].join(":");
    if (key !== lastLandKey) {
      lastLandKey = key;
      void tick().then(async () => {
        if (destroyed || typeof window === "undefined" || (await applyHash())) return;
        if (p.pool_window)
          await scrollLine(
            p.pool_window.target_conversation_key,
            p.pool_window.target_dialog_node_id,
            { focus: true, source: "hash" },
          );
        else if (q.changes && q.speaker && visSpMatches.length) {
          const hit = resolveSpeakerChangeLandingTarget(visSpMatches, visChgTargets);
          if (!hit) return;
          spStep.setIndex(hit.matchIdx);
          if (hit.changeIdx !== null) chgStep.setIndex(hit.changeIdx);
          await jumpSp(hit.match, q.speaker);
        } else if (q.changes && visChgTargets.length) {
          chgStep.setIndex(0);
          await jumpChg(visChgTargets[0]!);
        } else if (q.speaker && visSpMatches.length) {
          spStep.setIndex(0);
          await jumpSp(visSpMatches[0]!, q.speaker);
        } else if (hasCues && q.cue && cueMatches.length) {
          cueStep.setIndex(0);
          await jumpCue(cueMatches[0]!);
        }
      });
    }
    return () => {
      if (scriptEl === node) scriptEl = null;
    };
  };
  async function toggleSpot(
    kind: "speaker" | "cue",
    key: string,
    origin: SpeakerToggleOrigin,
    anchor?: SpeakerMatchAnchor | string | null,
  ): Promise<void> {
    const op = ++spotOp;
    const st = kind === "speaker" ? spStep : cueStep;
    const tr = resolveSpeakerToggleTransition(st.selected, key, origin);
    st.setSelected([...tr.nextSpeakers]);
    if (tr.removedSpeaker === null) mobileStepKind = kind;
    if (tr.removedSpeaker !== null) {
      if (!st.active) filterMatch = false;
      const cur = hl?.kind === "line" ? hl.speaker : hl?.kind === "redacted" ? hl.cueKey : null;
      if (hl?.source === "speaker" && (!st.active || cur === tr.removedSpeaker)) clearHl("speaker");
      return;
    }
    if (tr.shouldSyncMatchToAnchor) {
      st.setIndex(
        kind === "speaker"
          ? resolveSpeakerMatchIndex(visSpMatches, typeof anchor === "object" ? anchor : null)
          : typeof anchor === "string"
            ? Math.max(
                0,
                cueMatches.findIndex((i) => i.domKey === anchor),
              )
            : 0,
      );
      return;
    }
    if (tr.shouldCloseMobileDrawer) [st.hovered, mobOpen] = [null, false];
    if (!tr.shouldAutoScroll) return;
    await tick();
    if (destroyed || op !== spotOp || !st.has(key)) return;
    if (kind === "speaker" && visSpMatches[0]) await jumpSp(visSpMatches[0], key);
    else if (kind === "cue" && cueMatches[0]) await jumpCue(cueMatches[0], key);
  }
  function stepSpot(kind: "speaker" | "cue" | "change", delta: -1 | 1): void {
    const n =
      kind === "speaker"
        ? spStep.step(delta, visSpMatches.length)
        : kind === "cue"
          ? cueStep.step(delta, cueMatches.length)
          : chgStep.step(delta, visChgTargets.length);
    if (n === null) return;
    if (kind === "speaker") void jumpSp(visSpMatches[n]!);
    else if (kind === "cue") void jumpCue(cueMatches[n]!);
    else void jumpChg(visChgTargets[n]!);
  }
  function copyPermalink(convKey: string, nodeId: number): void {
    const hash = `node-${nodeId}`;
    const rel =
      !d.is_bounded && (col.kind === "talk_type" || poolDupes.has(nodeId))
        ? du.buildDialogueConversationUrl(convKey, {
            channel: ch,
            locale: loc,
            secondaryLocale: secLoc,
            hash,
          })
        : colUrl({
            changes: q.changes,
            conv: d.is_bounded && flat?.duplicateNodeIds.has(nodeId) ? convKey : null,
            node: !d.is_bounded ? nodeId : null,
            hash,
          });
    copyAbs(`link:${convKey}:${nodeId}`, rel);
  }
  const pickKey = (st: SpotlightStepper<string>, u: string | null) =>
    !st.active ? null : st.selected.length === 1 ? st.selected[0]! : u && st.has(u) ? u : null;
  function togglePoolSpeaker(name: string, fromDrawer = false): void {
    if (fromDrawer) mobOpen = false;
    const next = poolSpeaker === name ? null : name;
    navCol({ view: "conversations", node: null, speaker: next, page: 1 });
  }
  function clearPoolSpeaker(fromDrawer = false): void {
    if (fromDrawer) mobOpen = false;
    navCol({ view: "conversations", node: null, speaker: null, page: 1 });
  }
  function navCol(over: NavOver): void {
    if (over.changes === false) clearHl("change");
    const locale = over.locale ?? loc;
    const secondaryLocale =
      over.secondaryLocale !== undefined
        ? over.secondaryLocale
        : secLoc === locale
          ? locale === "CHS"
            ? "EN"
            : "CHS"
          : secLoc;
    const nextView = over.view ?? view;
    const viewChg = nextView !== view;
    const changes = nextView === "redacted" ? false : (over.changes ?? q.changes);
    const node = nextView === "redacted" ? null : over.node !== undefined ? over.node : q.node;
    const speaker =
      over.speaker !== undefined
        ? over.speaker
        : locale !== loc || nextView === "redacted" || node !== null
          ? null
          : d.is_bounded
            ? pickKey(spStep, q.speaker)
            : q.speaker;
    const keepPos =
      !viewChg &&
      over.node === undefined &&
      over.page === undefined &&
      (d.is_bounded || speaker === q.speaker);
    if (!keepPos) [hl, poolJumpErr] = [null, null];
    const ck = pickKey(cueStep, ds.resolveVoiceCueParam(cues, q.cue ?? null));
    const cue = hasCues && ck ? (cueLabels.get(ck) ?? q.cue ?? null) : null;
    const conv = keepPos ? q.conv : null;
    const preserveScroll = keepPos && over.changes === undefined;
    const page =
      over.page !== undefined
        ? over.page
        : viewChg || (!d.is_bounded && speaker !== q.speaker)
          ? 1
          : q.page;
    const hash =
      keepPos && typeof window !== "undefined" && window.location.hash.length > 1
        ? window.location.hash
        : null;
    if (preserveScroll)
      lastLandKey = [
        ch,
        cid,
        nextView,
        changes,
        speaker ?? "",
        conv ?? "",
        node ?? "",
        cue ?? "",
      ].join(":");
    const isSecToggle = over.secondaryLocale !== undefined && over.locale === undefined;
    if (isSecToggle) secondaryLoading = true;
    router.get(
      poolUrl({
        locale,
        secondaryLocale,
        view: nextView,
        changes,
        speaker,
        cue,
        conv,
        node,
        radius: q.radius,
        page,
        hash,
      }),
      {},
      {
        preserveState: true,
        preserveScroll,
        ...(isSecToggle ? { onFinish: () => (secondaryLoading = false) } : {}),
      },
    );
  }
  function switchChannel(channel: su.Channel): void {
    if (channel === ch) return;
    const nextView: du.DialogueCollectionView = channel === "BETA" ? view : "conversations";
    const changes =
      nextView === "conversations" && q.changes && Boolean(d.other_channel_has_changelog);
    const page =
      (!d.is_bounded && (q.changes || Boolean(q.speaker))) || nextView !== view ? 1 : q.page;
    router.get(
      poolUrl({
        channel,
        view: nextView,
        changes,
        speaker: nextView === "redacted" ? null : q.speaker,
        conv: q.conv,
        node: nextView === "redacted" ? null : q.node,
        radius: q.radius,
        page,
      }),
    );
  }
  function submitPoolJump(e: SubmitEvent): void {
    e.preventDefault();
    const cleaned = poolJumpInput.trim();
    if (!cleaned) {
      poolJumpErr = null;
      if (q.node !== null) navCol({ node: null, speaker: null, page: 1 });
      return;
    }
    const node = /^\d+$/.test(cleaned) ? Number.parseInt(cleaned, 10) : Number.NaN;
    if (!Number.isSafeInteger(node) || node < 0) {
      poolJumpErr = rt.poolJumpInvalid;
      return;
    }
    poolJumpErr = null;
    router.get(colUrl({ changes: q.changes, node, radius: q.radius, hash: `node-${node}` }));
  }
  const psBase = $derived({
    channel: ch,
    locale: loc,
    secondaryLocale: secLoc,
    showTechIds,
    changesMode: q.changes,
    diffDisplayMode: diffMode,
    highlightedLineKey: effHl.lineKey,
    onOpenHistory: (t: sh.HistoryTarget) => openHistory(t),
    onOpenSpeakerMenu: (tr: HTMLElement, tgt: Parameters<SpeakerActionPopover["open"]>[1]) =>
      speakerPop?.open(tr, tgt),
    onOpenLineMenu: (
      tr: HTMLElement,
      tgt: Parameters<LineActionPopover["open"]>[1],
      kb?: boolean,
    ) => linePop?.open(tr, tgt, kb),
    voiceMenu,
    ...voiceProps,
    onJumpToNode: (k: string, id: number) =>
      void scrollLine(k, id, { focus: true, source: "jump" }),
    onCopyPermalink: copyPermalink,
    onCopyLine: (id: string, text: string) => void clip.copy(id, text),
    copiedId: clip.copiedId,
  });
  const bndNavProps = $derived({
    locale: loc,
    isCue: isRedVoice,
    changesMode: q.changes,
    speakers,
    voiceCues: isRedVoice ? cues : [],
    outline: flat?.outline ?? [],
    unattachedSummary: flat?.unattachedSummary ?? null,
    sparklines: isRedVoice
      ? flatRed
        ? ds.buildSpeakerSparklines(flatRed.lines.length, flatRed.cueLineIndices)
        : new Map<string, readonly number[]>()
      : flat
        ? ds.buildSpeakerSparklines(flat.lines.length, flat.speakerLineIndices)
        : new Map<string, readonly number[]>(),
    colors: isRedVoice ? cueColors : spColors,
    selected: isRedVoice ? cueStep.selected : spStep.selected,
    ...panelProps,
    onToggle: (k: string, fr: boolean) =>
      void toggleSpot(isRedVoice ? "cue" : "speaker", k, fr ? "cast-drawer" : "cast-sidebar"),
    onClear: () => clearSpot(isRedVoice ? "cue" : "speaker"),
    onHover: (k: string | null) => (isRedVoice ? cueStep : spStep).setHovered(k),
    onJumpToSubquest: (id: number) => void scrollSubquest(id),
    onJumpToUnattached: () => void scrollAnchor("unattached-conversations"),
  });
  const subCls = (sk: "added" | "modified" | null, tgt: boolean) =>
    cn(
      SUB_BASE,
      q.changes && sk === "modified"
        ? "border-diff-mod-border bg-diff-mod/25"
        : q.changes && sk === "added"
          ? "border-diff-add-border bg-diff-add/25"
          : tgt
            ? "border-primary bg-accent/45"
            : "border-border-subtle",
      tgt && "border-primary ring-2 ring-primary/60",
    );
</script>

{#snippet filterCheck(
  checked: boolean,
  label: string,
  onChange: (v: boolean) => void,
  cls?: string,
)}
  <label class={cn("inline-flex min-h-6 cursor-pointer items-center gap-1.5 select-none", cls)}>
    <input
      type="checkbox"
      {checked}
      onchange={(e) => onChange(e.currentTarget.checked)}
      class="size-3.5 shrink-0 rounded border-input accent-primary"
    /><span>{label}</span>
  </label>
{/snippet}

{#snippet noChangesBanner()}
  <div data-tone="subtle" class="ui-banner flex-col items-stretch gap-2.5">
    <div class="ui-stack-xs">
      <p class="font-medium text-foreground">{fmt(rt.noChangesInLocale, { locale: loc })}</p>
      {#if counterSum && d.counterpart_locale}
        <p>
          {fmt(rt.noChangesCounterpartNotice, {
            locale: d.counterpart_locale,
            summary: counterSum,
          })}
        </p>
      {/if}
    </div>
    {#if counterSum && d.counterpart_locale}
      {const tl = $derived(d.counterpart_locale)}
      {const po = $derived(d.is_bounded ? {} : { page: 1 })}
      <div class="ui-row">
        <button {...BTN_XS} data-variant="primary" onclick={() => navCol({ locale: tl, ...po })}>
          {fmt(rt.switchToCounterpartLocale, { locale: tl })}
        </button>
        {#if secLoc === null}
          <button {...BTN_XS} onclick={() => navCol({ secondaryLocale: tl, ...po })}>
            {rt.enableBilingualView}
          </button>
        {/if}
      </div>
    {/if}
  </div>
{/snippet}

{#snippet stepControls(idx: number, total: number, onStep: (d: -1 | 1) => void, compact = false)}
  <div class="inline-flex items-center gap-1">
    {#each
      [
        [-1, rt.prevMatch],
        [1, rt.nextMatch],
      ] as const as [dl, lbl] (dl)
    }
      {#if dl === 1}
        <span class="ui-meta-xs min-w-12 text-center">
          {total > 0 ? `${idx + 1} / ${total}` : "0 / 0"}
        </span>
      {/if}
      <button
        {...BTN_XS}
        disabled={!total}
        onclick={() => onStep(dl)}
        aria-label={lbl}
        title={compact ? lbl : undefined}
      >
        {#if dl === -1}<Ic.ChevronLeft class="size-3.5" />{/if}
        <span class={compact ? "hidden sm:inline" : undefined}>{lbl}</span>
        {#if dl === 1}<Ic.ChevronRight class="size-3.5" />{/if}
      </button>
    {/each}
  </div>
{/snippet}

{#snippet spotlightBar(kind: "speaker" | "cue")}
  {const isSp = $derived(kind === "speaker")}
  {const st = $derived(isSp ? spStep : cueStep)}
  {const colors = $derived(isSp ? spColors : cueColors)}
  {const total = $derived(isSp ? visSpMatches.length : cueMatches.length)}
  <div data-tone="accent" class="ui-banner">
    <div class="ui-row-sm">
      {#each st.selected as key (key)}
        {const label = $derived(isSp ? key : (cueLabels.get(key) ?? key))}
        <button
          type="button"
          aria-label={fmt(i18n.t.search.filters.chipRemove, { label })}
          onclick={() => void toggleSpot(kind, key, "chip")}
          class={cn("ui-pill h-auto py-0.5 hover:border-primary/50", !isSp && "font-mono")}
        >
          <span
            class="size-2 rounded-full bg-[var(--dot-color)]"
            style:--dot-color={colors.get(key) ?? "var(--primary)"}
            aria-hidden="true"
          ></span>
          <svelte:element this={isSp ? "span" : "code"} lang={isSp ? priLang : "en"}>
            {label}
          </svelte:element>
          <Ic.X class="size-3 text-muted-foreground" />
        </button>
      {/each}
      {#if isSp && st.selected.length === 1}
        {const sl = $derived(i18n.t.search.searchInAllText)}
        <sh.AppLink
          href={searchHref({ secondary_locale: secLoc, speaker_name: st.selected[0]! })}
          title={sl}
          aria-label={sl}
          data-size="xs"
          data-variant="subtle"
          class="ui-btn px-2 text-muted-foreground hover:text-primary"
        >
          <Ic.Search class="size-3" /><span class="hidden sm:inline">{sl}</span>
        </sh.AppLink>
      {/if}
    </div>
    <div class="ui-row">
      {@render stepControls(st.safeIndex(total), total, (dl) => stepSpot(kind, dl))}
      {#if isSp || isRedVoice}
        {@render filterCheck(filterMatch, rt.filterMatchingConvs, (v) => (filterMatch = v))}
      {/if}
    </div>
  </div>
{/snippet}

{#snippet poolSpeakerBar(speaker: string)}
  {const sl = $derived(i18n.t.search.searchInAllText)}
  <div data-tone="accent" class="ui-banner">
    <div class="ui-row-sm">
      <button
        type="button"
        aria-label={fmt(i18n.t.search.filters.chipRemove, { label: speaker })}
        onclick={() => clearPoolSpeaker()}
        class="ui-pill h-auto py-0.5 hover:border-primary/50"
      >
        <span
          class="size-2 rounded-full bg-[var(--dot-color)]"
          style:--dot-color={poolSpColors.get(speaker) ?? "var(--primary)"}
          aria-hidden="true"
        ></span>
        <span lang={priLang}>{speaker}</span>
        <Ic.X class="size-3 text-muted-foreground" />
      </button>
      <sh.AppLink
        href={searchHref({ secondary_locale: secLoc, speaker_name: speaker })}
        title={sl}
        aria-label={sl}
        data-size="xs"
        data-variant="subtle"
        class="ui-btn px-2 text-muted-foreground hover:text-primary"
      >
        <Ic.Search class="size-3" /><span class="hidden sm:inline">{sl}</span>
      </sh.AppLink>
    </div>
    {#if p.pool_page}
      <span class="ui-meta-xs">
        {cnt(
          q.changes && p.pool_page.changes_only ? rt.poolChangedConvsCount : bt.conversationsCount,
          p.pool_page.total_conversations,
        )}
      </span>
    {/if}
  </div>
{/snippet}

{#snippet mobileStickyBar(isPool: boolean)}
  {const bothActive = $derived(!isPool && q.changes && (hasSpSpot || hasCueSpot))}
  {const toolsActive = $derived((!isPool && anyFilter) || (q.changes && diffMode === "latest"))}
  <div
    class="flex max-h-12 min-h-10 items-center justify-between gap-1.5 rounded-lg border border-border bg-card px-2 py-1 text-xs shadow-xs lg:hidden"
  >
    <div class="flex min-w-0 flex-1 [scrollbar-width:none] items-center gap-1 overflow-x-auto">
      {#if isPool && poolSpeaker !== null}
        <button
          type="button"
          aria-label={fmt(i18n.t.search.filters.chipRemove, { label: poolSpeaker })}
          onclick={() => clearPoolSpeaker()}
          class="inline-flex h-7 shrink-0 items-center gap-1 rounded-full border border-primary/40 bg-accent/55 px-2 text-xs font-medium text-foreground"
        >
          <span
            class="size-2 shrink-0 rounded-full bg-[var(--dot-color)]"
            style:--dot-color={poolSpColors.get(poolSpeaker) ?? "var(--primary)"}
            aria-hidden="true"
          ></span>
          <span lang={priLang} class="max-w-32 truncate">{poolSpeaker}</span>
          <Ic.X class="size-3 shrink-0 text-muted-foreground" />
        </button>
        {#if p.pool_page}
          <span class="ui-meta-xs shrink-0 px-1">
            {cnt(
              q.changes && p.pool_page.changes_only
                ? rt.poolChangedConvsCount
                : bt.conversationsCount,
              p.pool_page.total_conversations,
            )}
          </span>
        {/if}
      {/if}
      {#if !isPool}
        {#each
          [
            ...(hasCueSpot
              ? cueStep.selected.map(
                  (key) => ["cue", key, cueLabels.get(key) ?? key, cueColors.get(key)] as const,
                )
              : []),
            ...(hasSpSpot
              ? spStep.selected.map((key) => ["speaker", key, key, spColors.get(key)] as const)
              : []),
          ] as const as [kind, key, label, color] (`${kind}:${key}`)
        }
          {const isAct = $derived(activeMobStep === kind)}
          {#if bothActive}
            <span
              class={cn(
                "inline-flex h-7 shrink-0 items-center overflow-hidden rounded-full border text-xs",
                isAct
                  ? "border-primary bg-accent font-semibold text-accent-foreground"
                  : "border-border bg-surface-subtle text-foreground",
              )}
            >
              <button
                type="button"
                aria-pressed={isAct}
                onclick={() => (mobileStepKind = kind)}
                class={cn(
                  "inline-flex h-full items-center gap-1 pr-1 pl-2",
                  kind === "cue" && "font-mono",
                )}
              >
                <span
                  class="size-2 shrink-0 rounded-full bg-[var(--dot-color)]"
                  style:--dot-color={color ?? "var(--primary)"}
                  aria-hidden="true"
                ></span>
                <svelte:element
                  this={kind === "speaker" ? "span" : "code"}
                  lang={kind === "speaker" ? priLang : "en"}
                  class="max-w-28 truncate"
                >
                  {label}
                </svelte:element>
              </button>
              <button
                type="button"
                aria-label={fmt(i18n.t.search.filters.chipRemove, { label })}
                onclick={() => void toggleSpot(kind, key, "chip")}
                class="inline-flex h-full items-center px-1.5 text-muted-foreground hover:text-foreground"
              >
                <Ic.X class="size-3" />
              </button>
            </span>
          {:else}
            <button
              type="button"
              aria-label={fmt(i18n.t.search.filters.chipRemove, { label })}
              onclick={() => void toggleSpot(kind, key, "chip")}
              class={cn(
                "inline-flex h-7 shrink-0 items-center gap-1 rounded-full border border-primary/40 bg-accent/55 px-2 text-xs font-medium text-foreground",
                kind === "cue" && "font-mono",
              )}
            >
              <span
                class="size-2 shrink-0 rounded-full bg-[var(--dot-color)]"
                style:--dot-color={color ?? "var(--primary)"}
                aria-hidden="true"
              ></span>
              <svelte:element
                this={kind === "speaker" ? "span" : "code"}
                lang={kind === "speaker" ? priLang : "en"}
                class="max-w-32 truncate"
              >
                {label}
              </svelte:element>
              <Ic.X class="size-3 shrink-0 text-muted-foreground" />
            </button>
          {/if}
        {/each}
      {/if}
      {#if q.changes}
        {const chgSel = $derived(isPool || activeMobStep === "change")}
        {const badges = $derived(chgBadges(isPool))}
        <button
          type="button"
          aria-pressed={!isPool ? chgSel : undefined}
          onclick={() => !isPool && (mobileStepKind = "change")}
          class={cn(
            "inline-flex h-7 shrink-0 items-center gap-1 rounded-full border px-2 text-xs font-medium",
            chgSel
              ? "border-diff-mod-border bg-diff-mod text-diff-mod-foreground"
              : "border-border bg-surface-subtle text-foreground",
          )}
        >
          <Ic.FileDiff class="size-3.5 shrink-0" />
          {#if badges.length > 0}
            <span class="font-mono text-[11px] tabular-nums">
              {badges.map((b) => b.text).join(" · ")}
            </span>
          {:else}
            <span class="truncate">{rt.changesBarTitle}</span>
          {/if}
        </button>
      {/if}
    </div>
    <div class="flex shrink-0 items-center gap-0.5">
      {#if !isPool}
        <button
          type="button"
          data-variant="ghost"
          disabled={!mobStepState.total}
          onclick={() => stepSpot(activeMobStep, -1)}
          aria-label={rt.prevMatch}
          title={rt.prevMatch}
          class="ui-icon-btn ui-hit-expand"
        >
          <Ic.ChevronLeft class="size-3.5" />
        </button>
        <span class="ui-meta-xs min-w-9 text-center">
          {mobStepState.total > 0 ? `${mobStepState.idx + 1}/${mobStepState.total}` : "0/0"}
        </span>
        <button
          type="button"
          data-variant="ghost"
          disabled={!mobStepState.total}
          onclick={() => stepSpot(activeMobStep, 1)}
          aria-label={rt.nextMatch}
          title={rt.nextMatch}
          class="ui-icon-btn ui-hit-expand"
        >
          <Ic.ChevronRight class="size-3.5" />
        </button>
      {/if}
      <button
        type="button"
        aria-haspopup="dialog"
        aria-expanded="false"
        aria-label={cm.moreActions}
        title={cm.moreActions}
        onclick={(e) =>
          stickyToolsPop?.open(e.currentTarget, isPool ? "pool" : "bounded", e.detail === 0)
        }
        class={cn(
          "ui-icon-btn ui-hit-expand",
          toolsActive && "border-primary/50 bg-accent text-accent-foreground",
        )}
      >
        <Ic.Ellipsis class="size-3.5" />
      </button>
    </div>
  </div>
{/snippet}

{#snippet changesBar(isPool: boolean)}
  <div data-tone="mod" class="ui-banner">
    <div class="ui-row">
      <span class="inline-flex items-center gap-1.5 font-semibold text-foreground">
        <Ic.FileDiff class="size-4 text-diff-mod-foreground" />{rt.changesBarTitle}
      </span>
      {#each chgBadges(isPool) as b, i (i)}
        <span class="ui-badge py-0.5" data-tone={b.tone}>
          {b.text}
        </span>
      {/each}
      {#if isPool && p.pool_page?.changes_only && poolSpeaker === null}
        <span class="ui-meta-xs">
          {cnt(rt.poolChangedConvsCount, p.pool_page.total_conversations)}
        </span>
      {/if}
    </div>
    <div class="ui-row">
      {#if !isPool}
        {@render stepControls(
          chgStep.safeIndex(visChgTargets.length),
          visChgTargets.length,
          (dl) => stepSpot("change", dl),
          true,
        )}
        {@render filterCheck(filterChg, rt.changesFilterConvs, (v) => (filterChg = v))}
      {/if}
      {@render sh.diffToggle(diffMode, (next) => (diffMode = next))}
      <button
        {...BTN_XS}
        onclick={() => navCol(isPool ? { changes: false, page: 1 } : { changes: false })}
      >
        <Ic.X class="size-3" />{rt.exitChangesMode}
      </button>
    </div>
  </div>
{/snippet}

{#snippet subquestHdr(step: ds.CoalescedSubquestStep, idx: number, muted: boolean)}
  <div class="flex min-w-0 flex-wrap items-baseline gap-2">
    <span
      class={cn(
        "font-mono text-xs",
        muted ? "font-medium text-muted-foreground/70" : "font-semibold text-primary",
      )}
    >
      {idx + 1}.
    </span>
    <h2
      lang={priLang}
      class={cn(
        "text-sm",
        muted ? "font-medium text-muted-foreground" : "font-semibold text-foreground",
      )}
    >
      {step.label}
    </h2>
    {#if secLoc && step.secondaryLabel}
      <span
        lang={secLang}
        class={cn("text-xs", muted ? "text-muted-foreground/75" : "text-muted-foreground")}
      >
        {step.secondaryLabel}
      </span>
    {/if}
  </div>
  {#if showTechIds}
    <code
      lang="en"
      class={cn(
        "ui-meta-xs max-w-full min-w-0 break-words",
        muted
          ? "text-muted-foreground/75"
          : step.subquestIds.length > 1 && "text-muted-foreground/80",
      )}
    >
      {#each step.subquestIds as id, i (id)}
        {i === 0 ? "subquest:" : ", "}<span
          class={
            step.subquestIds.length > 1 && step.hasContent && id === step.subquestId
              ? "font-semibold text-foreground"
              : undefined
          }
        >
          {id}
        </span>
      {/each}
    </code>
  {/if}
{/snippet}

{#snippet subText(
  text: string,
  change: { readonly kind?: string; readonly diff?: readonly DiffBlock[] } | null | undefined,
  lang: string,
)}
  {#if
    q.changes &&
    diffMode === "diff" &&
    change?.kind === "modified" &&
    (change.diff?.length ?? 0) > 0
  }
    <DiffView blocks={change.diff ?? []} {text} {lang} />
  {:else}
    {text}
  {/if}
{/snippet}

{#snippet subtitleCard(sub: T.SubtitleView)}
  {const domId = $derived(`subtitle-${sub.cutscene_id}-${sub.text_key}`)}
  {const sk = $derived(ds.resolveSubtitleChangeKind(sub))}
  {const subBadges = $derived(
    q.changes
      ? ds.resolveInlineChangeBadges(sub.change?.kind, sub.secondary?.change?.kind, loc, secLoc)
      : [],
  )}
  <article id={domId} tabindex="-1" class={subCls(sk, effHl.subtitleId === domId)}>
    <header class="ui-between">
      <div class="ui-row-sm">
        <Film class="size-3.5 text-primary" />
        <span class="text-xs font-semibold text-foreground">{rt.cutsceneSubtitleBadge}</span>
        {#if showTechIds}
          <code lang="en" class="ui-meta-xs">cutscene:{sub.cutscene_id} · {sub.text_key}</code>
        {/if}
        {#each subBadges as b (`${b.localePrefix ?? "all"}:${b.kind}`)}
          <span class="ui-badge" data-tone={b.tone} data-size="xs">
            {b.localePrefix ? `${b.localePrefix} ${cm[b.kind]}` : cm[b.kind]}
          </span>
        {/each}
      </div>
      {@render dui.lineActions({
        copiedId: clip.copiedId,
        copyLineId: `sub:${domId}`,
        copyLinkId: `sublink:${domId}`,
        onCopyLine: () => void clip.copy(`sub:${domId}`, sub.text ?? ""),
        onCopyPermalink: () =>
          copyAbs(`sublink:${domId}`, colUrl({ changes: q.changes, hash: domId })),
        onOpenHistory: () =>
          openHistory({
            textKey: sub.text_key,
            textSource: "Subtitle",
            locale: loc,
            secondaryLocale: secLoc,
            channel: ch,
          }),
      })}
    </header>
    <div class={cn(secLoc !== null && "grid gap-2 md:grid-cols-2 md:gap-0")}>
      <div lang={priLang} class={cn("ui-prose", secLoc && "md:pr-4")}>
        {@render subText(sub.text ?? "", sub.change, priLang)}
      </div>
      {#if secLoc !== null}
        <div lang={secLang} class="ui-prose ui-bilingual-split">
          {#if sub.secondary?.text}
            {@render subText(sub.secondary.text, sub.secondary.change, secLang)}
          {:else}
            <span class="ui-italic-note">
              {fmt(i18n.t.search.results.noSecondary, { locale: secLoc })}
            </span>
          {/if}
        </div>
      {/if}
    </div>
  </article>
{/snippet}

{#snippet playscript(conversation: T.ConversationView, isPool = false)}
  <PlayscriptConversation
    {...psBase}
    {conversation}
    showConversationHeader={isPool}
    selectedSpeakers={isPool ? (poolSpeaker ? poolSelSet : undefined) : spStep.selectedSet}
    speakerColors={isPool ? (poolSpeaker ? poolSpColors : undefined) : spColors}
    duplicateNodeIds={isPool ? poolDupes : (flat?.duplicateNodeIds ?? new Set())}
  />
{/snippet}

{#snippet redactedSec(list: readonly T.RedactedTalkView[], heading?: string, bounded = true)}
  <RedactedTalksSection
    talks={list}
    locale={loc}
    secondaryLocale={secLoc}
    {showTechIds}
    copiedId={clip.copiedId}
    {heading}
    framed={bounded}
    openTalkIds={bounded ? openRedSet : undefined}
    onToggleTalk={bounded ? toggleRed : undefined}
    hideHeaderExpandButton={bounded}
    selectedVoiceCues={bounded && hasCues ? cueStep.selectedSet : undefined}
    voiceCueColors={bounded && hasCues ? cueColors : undefined}
    highlightedRedactedKey={bounded ? effHl.redactedKey : undefined}
    onToggleVoiceCue={
      bounded && hasCues ? (ck, dk) => void toggleSpot("cue", ck, "inline-popover", dk) : undefined
    }
    {...voiceProps}
    onCopyText={(id, val) => void clip.copy(id, val)}
  />
{/snippet}

{#snippet collectionHeader()}
  {const chVer = $derived(ch === "BETA" ? p.bundle.latest_beta : p.bundle.latest_rel)}
  {const poolDesc = $derived(d.is_bounded ? null : du.getPoolDescription(cid, i18n.t))}
  <header class="ui-page-hdr">
    {@render sh.breadcrumbs(crumbItems)}
    <div class="flex flex-wrap items-start justify-between gap-3">
      <div class="flex min-w-0 flex-col gap-1.5">
        <div class="ui-row-sm">
          <span
            class={cn("ui-badge", col.quest_family && "font-mono")}
            data-tone="sec"
            data-size="md"
            lang={col.quest_family ? "en" : undefined}
          >
            {col.quest_family || du.getCollectionKindLabel(col.kind, i18n.t)}
          </span>
          <code lang="en" class="ui-meta">{cid}</code>
          {#if col.quest_tag}{@render dui.tagPill(col.quest_tag, loc, ch)}{/if}
          {#if d.series_ref}
            {@render dui.seriesPill(d.series_ref.series_id, loc, ch, {
              title: d.series_ref.title,
            })}
          {/if}
          {#if d.is_new_in_changelog}
            {@render sh.statusBadge("new", { size: "md", version: chVer })}
          {:else if
            !du.hasCollectionChangelogUpdates(d, secLoc !== null) &&
            (d.changelog_redacted_line_count ?? 0) > 0
          }
            {@render sh.statusBadge("changed", { size: "md", version: chVer })}
          {/if}
        </div>
        <h1 lang={d.is_bounded ? priLang : undefined} class="ui-h1">{displayTitle}</h1>
        {#if secLoc && d.is_bounded && d.secondary_title}
          <p
            lang={secLang}
            class="line-clamp-1 text-xs font-medium text-muted-foreground sm:line-clamp-none sm:text-sm"
          >
            {d.secondary_title}
          </p>
        {/if}
        {#if d.is_bounded && (col.desc || (secLoc && d.secondary_desc))}
          {const hasBothDesc = $derived(Boolean(col.desc && secLoc && d.secondary_desc))}
          {const showDescToggle = $derived(descExpanded || descClamped || hasBothDesc)}
          <div class="flex max-w-3xl flex-col gap-1">
            {#if col.desc}
              <p
                {@attach measureDesc}
                lang={priLang}
                class={cn(DESC_P, !descExpanded && "line-clamp-2")}
              >
                {col.desc}
              </p>
            {/if}
            {#if secLoc && d.secondary_desc && (descExpanded || !col.desc)}
              <p
                {@attach !col.desc ? measureDesc : undefined}
                lang={secLang}
                class={cn(DESC_P, "text-muted-foreground/85", !descExpanded && "line-clamp-2")}
              >
                {d.secondary_desc}
              </p>
            {/if}
            {#if showDescToggle}
              <button
                type="button"
                aria-expanded={descExpanded}
                onclick={() => (descExpanded = !descExpanded)}
                class="ui-hit-expand w-fit text-xs font-medium text-primary hover:underline"
              >
                {descExpanded ? rt.showLess : rt.showMore}
              </button>
            {/if}
          </div>
        {:else if !d.is_bounded && poolDesc}
          <p lang="en" class="ui-meta max-w-3xl">
            {poolDesc}
          </p>
        {/if}
        <div class="ui-row text-xs text-muted-foreground">
          <span>
            {cnt(bt.conversationsCount, col.conversation_count ?? 0)} ·
            {cnt(i18n.t.search.filters.speakerLines, col.line_count ?? 0)}
          </span>
          {#if d.is_bounded && (d.voiced_line_count ?? 0) > 0}
            <span aria-hidden="true">·</span>{@render dui.voicedCount(
              d.voiced_line_count ?? 0,
              dt.voice.scriptedTooltip,
            )}
          {/if}
          {#if (d.subtitle_count ?? 0) > 0}
            <span aria-hidden="true">·</span><span>
              {cnt(bt.subtitlesCount, d.subtitle_count ?? 0)}
            </span>
          {/if}
          {#if redLines > 0}
            {@render dui.redactedBadges(redLines, d.redacted_voiced_line_count, {
              voicedTone: "neutral",
              voicedTitle: dt.voice.scriptedTooltip,
            })}
          {/if}
          {#if qCont && flat?.unattachedSummary}
            <span aria-hidden="true">·</span>
            <button
              type="button"
              onclick={() => void scrollAnchor("unattached-conversations")}
              class="ui-badge border-primary/35 bg-accent/45 text-accent-foreground transition-colors hover:border-primary/60 hover:bg-accent"
            >
              {flat.unattachedSummary.convCount > 0
                ? cnt(rt.unattachedJumpLink, flat.unattachedSummary.convCount)
                : rt.unattachedConversations}<Ic.ArrowDown class="size-3 shrink-0" />
            </button>
          {/if}
        </div>
      </div>
      <div class="ui-row">
        {@render sh.localeSwitcher(
          loc,
          (l) => navCol({ locale: l, ...pageReset }),
          p.supported_locales,
          {
            secondary: {
              active: secLoc !== null,
              onToggle: () =>
                navCol({ secondaryLocale: secLoc === null ? counterpart : null, ...pageReset }),
              loading: secondaryLoading,
            },
          },
        )}
        <button
          type="button"
          aria-pressed={showTechIds}
          data-variant={showTechIds ? "accent" : undefined}
          onclick={() => (showTechIds = !showTechIds)}
          class={cn(
            "ui-btn hidden sm:inline-flex",
            !showTechIds && "text-muted-foreground hover:text-foreground",
          )}
        >
          <Ic.Hash class="size-3.5" />{rt.showTechIds}
        </button>
        {#if
          du.hasCollectionChangelogUpdates(d, secLoc !== null) &&
          (!q.changes || view === "redacted")
        }
          <button
            type="button"
            data-variant="mod"
            onclick={() =>
              navCol(
                d.is_bounded
                  ? { changes: true }
                  : { view: "conversations", changes: true, node: null, page: 1 },
              )
            }
            class="ui-btn max-w-full"
          >
            <Ic.FileDiff class="size-3.5 shrink-0" />
            <span class="truncate">
              {fmt(rt.viewChangesPill, {
                summary: chgBadges(true)
                  .map((b) => b.text)
                  .join(" · "),
              })}
            </span>
          </button>
        {/if}
        {#if (col.line_count ?? 0) > 0 || (d.subtitle_count ?? 0) > 0}
          <sh.AppLink
            href={searchHref({ collection_id: cid })}
            class="ui-btn hidden hover:border-primary/50 hover:bg-surface-subtle sm:inline-flex"
          >
            <Ic.Search class="size-3.5" />{rt.searchInCollection}
          </sh.AppLink>
        {/if}
        {#if d.is_bounded ? hasBoundedNav : (d.speaker_count ?? 0) > 0}
          {#each [true, false] as isDesk (isDesk)}
            <button
              type="button"
              aria-expanded={isDesk ? deskOpen : mobOpen}
              onclick={() => (isDesk ? (deskOpen = !deskOpen) : (mobOpen = true))}
              class={cn(
                "ui-btn hover:border-primary/50",
                isDesk ? "hidden xl:inline-flex" : "inline-flex xl:hidden",
              )}
            >
              <PanelRightOpen class="size-3.5" />{navPanelLabel}
            </button>
          {/each}
        {/if}
        <button
          type="button"
          data-size="icon"
          data-variant={showTechIds ? "accent" : undefined}
          aria-haspopup="dialog"
          aria-expanded="false"
          aria-label={cm.moreActions}
          title={cm.filters}
          onclick={(e) => headerToolsPop?.open(e.currentTarget, "tools", e.detail === 0)}
          class="ui-btn sm:hidden"
        >
          <Ic.Ellipsis class="size-4" />
        </button>
      </div>
    </div>
    {#if (d.activities?.length ?? 0) > 0 || adjNav}
      <div class="ui-between pt-1 text-xs">
        {@render dui.activityPills(d.activities ?? [], loc, ch)}
        {#if adjNav}
          <div class="flex items-center gap-2">
            {#if adjNav.prevId}
              <sh.AppLink href={colUrl({}, `quest:${adjNav.prevId}`)} class={ACT_LINK}>
                <Ic.ArrowLeft class="size-3" />{rt.prevQuest}
              </sh.AppLink>
            {/if}
            {#if adjNav.seriesId !== null && adjNav.counter}
              <sh.AppLink
                href={du.buildDialogueSeriesUrl(adjNav.seriesId, loc, ch)}
                class="ui-link ui-meta-xs"
              >
                {adjNav.counter}
              </sh.AppLink>
            {/if}
            {#if adjNav.nextId}
              <sh.AppLink href={colUrl({}, `quest:${adjNav.nextId}`)} class={ACT_LINK}>
                {rt.nextQuest}<Ic.ArrowRight class="size-3" />
              </sh.AppLink>
            {/if}
          </div>
        {/if}
      </div>
    {/if}
  </header>
{/snippet}

{#snippet boundedView()}
  <div class="flex items-start gap-5">
    <div class="ui-stack min-w-0 flex-1">
      {#if hasActiveBar || showMobileMinimap}
        <div
          {@attach observeSticky}
          class="sticky top-[var(--sticky-header-offset,0px)] z-20 -mx-4 flex flex-col gap-1.5 border-b border-border-subtle bg-background px-4 py-1.5 sm:-mx-6 sm:px-6 lg:mx-0 lg:border-b-0 lg:bg-transparent lg:px-0 lg:py-0 lg:pt-1"
        >
          {#if hasActiveBar}
            {@render mobileStickyBar(false)}
            <div class="hidden lg:flex lg:flex-col lg:gap-1.5">
              {#if hasCueSpot}{@render spotlightBar("cue")}{/if}
              {#if hasSpSpot}{@render spotlightBar("speaker")}{/if}
              {#if q.changes}{@render changesBar(false)}{/if}
            </div>
          {/if}
          <VerticalMinimap
            model={minimapModel}
            visibleLines={minimapLines}
            scriptContainer={scriptEl}
            changesMode={isRedVoice ? false : q.changes}
            targetLineIndex={targetVisIdx}
            stickyMobile={false}
            showMobile={showMobileMinimap}
            stickyOffset={stickyOffsetPx}
            onScrubToLine={(it, o) =>
              "line" in it
                ? void scrollLine(it.convKey, it.nodeId, { highlight: false })
                : void scrollRedLine(it, { highlight: false, autoOpen: !(o?.dragging ?? false) })
            }
          />
        </div>
        {#if q.changes && flat && !flat.changedLineIndices.length && !flat.changedSubtitles.length}
          {@render noChangesBanner()}
        {/if}
      {:else if minimapLines.length > 0}
        <VerticalMinimap
          model={minimapModel}
          visibleLines={minimapLines}
          scriptContainer={scriptEl}
          changesMode={isRedVoice ? false : q.changes}
          targetLineIndex={targetVisIdx}
          stickyMobile={false}
          showMobile={false}
          stickyOffset={0}
          onScrubToLine={(it, o) =>
            "line" in it
              ? void scrollLine(it.convKey, it.nodeId, { highlight: false })
              : void scrollRedLine(it, { highlight: false, autoOpen: !(o?.dragging ?? false) })
          }
        />
      {/if}
      {#if redLines > 0}
        <div
          data-tone="warn"
          class="ui-banner flex-col items-stretch gap-3 sm:flex-row sm:items-center sm:justify-between"
        >
          <div class="flex min-w-0 flex-1 items-start gap-2.5">
            <Ic.EyeOff class="mt-0.5 size-4 shrink-0" />
            <p class="min-w-0 flex-1">
              {cnt(
                isFullRed
                  ? speakers.length > 0
                    ? rt.redactedBannerFull
                    : rt.redactedBannerFullNoCast
                  : rt.redactedBannerPartial,
                redLines,
              )}
            </p>
          </div>
          {#if talks.length > 0}
            <div class="flex shrink-0 items-center justify-between gap-2 sm:justify-end">
              <span class="font-mono text-[11px] tabular-nums opacity-85">
                {fmt(rdt.openTalksCount, { open: num(openRedCnt), total: num(talks.length) })}
              </span>
              <button {...BTN_XS} aria-expanded={allRedOpen} onclick={toggleAllRed}>
                {allRedOpen ? rdt.collapseAll : rdt.expandAll}
              </button>
            </div>
          {/if}
        </div>
      {/if}
      <div {@attach runLanding} class="ui-stack">
        {#if isBoundedEmpty}
          {@render sh.emptyState({ message: rt.noDialogueContent })}
        {:else if qCont}
          {#each steps as step, stepIdx (step.subquestId)}
            {const sqConvs = $derived(convOk(step.conversations))}
            {const sqSubs = $derived(step.subtitles.filter(subOk))}
            {const sqRed = $derived(redOk(step.redactedTalks))}
            {#if !step.hasContent}
              {#if !anyFilter}
                <div
                  id={`subquest-${step.subquestId}`}
                  tabindex="-1"
                  class="ui-scroll-target flex flex-wrap items-baseline justify-between gap-2 pb-0.5 text-muted-foreground"
                >
                  {@render subquestHdr(step, stepIdx, true)}
                </div>
              {/if}
            {:else if sqConvs.length || sqSubs.length || sqRed.length}
              <section
                id={`subquest-${step.subquestId}`}
                tabindex="-1"
                class="ui-scroll-target flex flex-col gap-2.5"
              >
                <div class="ui-section-div">{@render subquestHdr(step, stepIdx, false)}</div>
                {#each ds.interleaveSubquestContent(sqConvs, sqSubs) as item (item.key)}
                  {#if item.kind === "conversation"}
                    {@render playscript(item.conversation)}
                  {:else}
                    {@render subtitleCard(item.subtitle)}
                  {/if}
                {/each}
                {#if sqRed.length > 0}{@render redactedSec(sqRed)}{/if}
              </section>
            {/if}
          {/each}
          {#if uConvs.length || uSubs.length || uRed.length}
            <div id="unattached-conversations" tabindex="-1" class="ui-scroll-target ui-stack">
              {#if uConvs.length > 0}
                <section class="flex flex-col gap-2.5">
                  <div class="ui-section-div">
                    <h2 class="text-sm font-semibold text-foreground">
                      {rt.unattachedConversations}
                    </h2>
                    <span class="ui-meta">
                      {fmt(rt.unattachedSectionSummary, {
                        convs: num(uConvs.length),
                        lines: num(uLines),
                      })}
                    </span>
                  </div>
                  {#each uConvs as conv (conv.conversation_key)}{@render playscript(conv)}{/each}
                </section>
              {/if}
              {#if uSubs.length > 0}
                <section class="flex flex-col gap-2.5">
                  <h2
                    class="border-b border-border-subtle pb-1.5 text-sm font-semibold text-foreground"
                  >
                    {rt.unattachedSubtitles}
                  </h2>
                  {#each uSubs as sub (`${sub.cutscene_id}:${sub.text_key}`)}
                    {@render subtitleCard(sub)}
                  {/each}
                </section>
              {/if}
              {#if uRed.length > 0}{@render redactedSec(uRed, rdt.unattachedRedactedHeading)}{/if}
            </div>
          {/if}
        {:else if fCont}
          {#each fConvs as conv (conv.conversation_key)}{@render playscript(conv)}{/each}
          {#if fRed.length > 0}{@render redactedSec(fRed)}{/if}
        {/if}
      </div>
    </div>
    {#if hasBoundedNav}<BoundedNavPanel {...bndNavProps} />{/if}
  </div>
{/snippet}

{#snippet poolView()}
  {const tc = $derived(d.redacted_talk_count ?? p.redacted_page?.total_talks ?? 0)}
  {const redCount = $derived(
    tc > 0
      ? fmt(rdt.talksSummary, { talks: num(tc), lines: num(redLines) })
      : cnt(cm.redactedLines, redLines),
  )}
  <div class="ui-stack">
    {#if redLines > 0}
      <nav aria-label={cm.viewsAria} class="ui-seg grid w-full grid-cols-2 sm:inline-flex sm:w-fit">
        {#each
          [
            [
              "conversations",
              poolUrl(),
              rdt.tabConversations,
              num(col.conversation_count ?? 0),
              "bg-primary font-semibold text-primary-foreground",
            ],
            [
              "redacted",
              poolUrl({ view: "redacted" }),
              rdt.tabRedacted,
              redCount,
              "border border-warning-border bg-warning font-semibold text-warning-foreground",
            ],
          ] as const as [id, href, label, count, actCls] (id)
        }
          <sh.AppLink
            {href}
            aria-current={view === id ? "page" : undefined}
            class={cn(
              POOL_TAB,
              view === id ? actCls : "text-muted-foreground hover:bg-muted hover:text-foreground",
            )}
          >
            {#if id === "redacted"}<Ic.EyeOff class="size-3.5 shrink-0" />{/if}{label}<span
              class="font-mono text-[11px] tabular-nums opacity-85"
            >
              {count}
            </span>
          </sh.AppLink>
        {/each}
      </nav>
    {/if}
    {#if view === "redacted"}
      {#if cues.length > 0}
        {const unvoiced = $derived(Math.max(0, redLines - (d.redacted_voiced_line_count ?? 0)))}
        <section
          aria-label={rdt.voiceCuesTitle}
          class="archival-card ui-stack-sm px-4 py-3 text-xs"
        >
          <div class="ui-row-sm">
            <Ic.Volume2 class="size-3.5 shrink-0 text-primary" />
            <h2 class="text-xs font-semibold text-foreground">{rdt.voiceCuesTitle}</h2>
            <span class="ui-badge font-mono">
              {fmt(rdt.voicedRatio, {
                voiced: num(d.redacted_voiced_line_count ?? 0),
                total: num(redLines),
              })}
            </span>
          </div>
          <p class="text-[11px] leading-relaxed text-muted-foreground">{rdt.voiceCuesNote}</p>
          <div class="ui-row-sm">
            {#each cues as cue (ds.voiceCueKey(cue))}
              {const ck = $derived(ds.voiceCueKey(cue))}
              {const sel = $derived(activeCueKey === ck)}
              <button
                type="button"
                aria-pressed={sel}
                data-active={sel ? "" : undefined}
                title={cue.sample_file}
                onclick={() => (activeCueKey = sel ? null : ck)}
                class={cn(
                  "ui-pill h-auto py-0.5 font-mono text-[11px] tabular-nums",
                  i18n.lang === "zh-Hans" ? "gap-0" : "gap-1",
                )}
              >
                <code lang="en">{ds.formatVoiceCueLabel(cue)}</code>
                <span class={sel ? "opacity-85" : "text-muted-foreground"}>
                  {i18n.lang === "zh-Hans"
                    ? `（${num(cue.voiced_line_count)}）`
                    : `(${num(cue.voiced_line_count)})`}
                </span>
              </button>
            {/each}
            {#if unvoiced > 0}
              <span class="ui-badge bg-card px-2.5 py-0.5 font-normal">
                {sh.parenCount(rt.unvoicedLineLabel, unvoiced)}
              </span>
            {/if}
          </div>
          {#if activeCue}
            <div class="ui-between border-t border-border-subtle pt-2 text-xs">
              <span class="font-medium text-foreground">
                {fmt(rdt.cueFilterActive, { cue: ds.formatVoiceCueLabel(activeCue) })}
              </span>
              <button {...BTN_XS} onclick={() => (activeCueKey = null)}>
                <Ic.X class="size-3" />{rdt.clearCueFilter}
              </button>
            </div>
          {/if}
        </section>
      {/if}
    {:else}
      {#if q.changes || poolSpeaker !== null}
        <div
          {@attach observeSticky}
          class="sticky top-[var(--sticky-header-offset,0px)] z-20 -mx-4 flex flex-col gap-1.5 border-b border-border-subtle bg-background px-4 py-1.5 sm:-mx-6 sm:px-6 lg:mx-0 lg:border-b-0 lg:bg-transparent lg:px-0 lg:py-0"
        >
          {@render mobileStickyBar(true)}
          <div class="hidden lg:flex lg:flex-col lg:gap-1.5">
            {#if poolSpeaker !== null}{@render poolSpeakerBar(poolSpeaker)}{/if}
            {#if q.changes}{@render changesBar(true)}{/if}
          </div>
        </div>
      {/if}
      {#if redLines > 0}
        <div
          role="status"
          data-tone="warn"
          class="ui-banner flex-col items-stretch gap-2.5 px-3.5 py-2.5 sm:flex-row sm:items-center sm:justify-between"
        >
          <div class="flex min-w-0 flex-1 items-start gap-2">
            <Ic.EyeOff class="mt-0.5 size-4 shrink-0" />
            <p class="min-w-0 leading-relaxed">{cnt(rt.redactedBannerPool, redLines)}</p>
          </div>
          <sh.AppLink
            href={poolUrl({ view: "redacted" })}
            data-size="sm"
            class="ui-btn w-full border-warning-border bg-card/85 px-2.5 text-warning-foreground hover:bg-card sm:w-auto"
          >
            {rdt.viewRedactedCta}<Ic.ArrowRight class="size-3.5" />
          </sh.AppLink>
        </div>
      {/if}
      <div class="archival-card ui-between gap-3 p-3.5">
        <form
          onsubmit={submitPoolJump}
          class="flex w-full flex-col gap-1.5 sm:w-auto sm:flex-row sm:items-center sm:gap-2"
        >
          <label for="pool-node-jump" class="ui-kicker">{rt.poolJumpLabel}</label>
          <div class="flex min-w-0 items-center gap-2">
            <input
              id="pool-node-jump"
              type="text"
              inputmode="numeric"
              bind:value={poolJumpInput}
              placeholder={rt.poolJumpPlaceholder}
              class="ui-input min-w-0 flex-1 rounded-md bg-background font-mono placeholder:font-sans sm:w-44 sm:flex-none md:text-xs"
            />
            <button type="submit" data-variant="primary" class="ui-btn text-sm">{cm.jump}</button>
          </div>
        </form>
        {#if p.pool_window}
          <div class="ui-row-sm">
            {#each
              [
                ["earlier", rt.poolWindowEarlier],
                ["later", rt.poolWindowLater],
              ] as const as [dir, lbl] (dir)
            }
              {const href = $derived(poolStepHref(dir))}
              <button {...BTN_XS} disabled={!href} onclick={() => href && router.get(href)}>
                {#if dir === "earlier"}<Ic.ChevronLeft class="size-3.5" />{/if}{lbl}{#if
                  dir === "later"
                }
                  <Ic.ChevronRight class="size-3.5" />
                {/if}
              </button>
            {/each}
            <sh.AppLink
              href={colUrl({ changes: q.changes })}
              class="archival-action bg-surface-subtle hover:border-border hover:text-foreground"
            >
              {rt.poolBackToPages}
            </sh.AppLink>
          </div>
        {/if}
      </div>
      {#if poolErr !== null}{@render sh.errorAlert(poolErr, { compact: true })}{/if}
      {#if p.pool_window}
        {const pw = $derived(p.pool_window)}
        <div
          class="rounded-lg border border-primary/30 bg-accent/35 px-3.5 py-2 text-xs text-foreground"
        >
          {fmt(rt.poolWindowBanner, {
            node: pw.target_dialog_node_id,
            start: num(pw.start_seq_idx + 1),
            end: num(pw.end_seq_idx + 1),
            total: num(pw.total_conversations),
          })}
        </div>
      {/if}
    {/if}
    <div class="flex items-start gap-5">
      <div {@attach runLanding} class="flex min-w-0 flex-1 flex-col gap-3">
        {#if poolEmpty === "no_changes"}
          {@render noChangesBanner()}
        {:else if poolEmpty && poolEmpty !== "hidden"}
          {@render sh.emptyState(poolEmpty)}
        {:else if view === "redacted"}
          <section
            id="redacted-talks"
            class="flex scroll-mt-[calc(var(--sticky-header-offset)+2rem)] flex-col gap-2.5"
          >
            {@render redactedSec(
              visPoolRed,
              cnt(
                rdt.poolRedactedHeading,
                activeCue ? visPoolRed.length : (p.redacted_page?.total_talks ?? visPoolRed.length),
              ),
              false,
            )}
          </section>
        {:else if poolEmpty !== "hidden"}
          {#each poolConvs as conv (conv.conversation_key)}{@render playscript(conv, true)}{/each}
        {/if}
        {#if view === "redacted" ? p.redacted_page !== null : p.pool_page !== null}
          <PaginationBar
            page={q.page}
            total={
              view === "redacted" ? p.redacted_page!.total_talks : p.pool_page!.total_conversations
            }
            limit={q.limit}
            buildPageUrl={(page) =>
              poolUrl(
                view === "redacted"
                  ? { view: "redacted", page }
                  : { changes: q.changes, speaker: poolSpeaker, page },
              )
            }
          />
        {/if}
      </div>
      {#if (d.speaker_count ?? 0) > 0}
        <BoundedNavPanel
          locale={loc}
          pool={{
            channel: ch,
            collectionId: cid,
            shortSha: p.bundle.short_sha,
            totalSpeakerCount: d.speaker_count ?? 0,
          }}
          selected={poolSelList}
          colors={poolSpColors}
          onToggle={(k, fr) => togglePoolSpeaker(k, fr)}
          onClear={(fr) => clearPoolSpeaker(fr)}
          {...panelProps}
        />
      {/if}
    </div>
  </div>
{/snippet}

<svelte:window onhashchange={() => void applyHash()} />
<svelte:head>
  <title>{displayTitle} — {cm.dialogueBrowser} — {i18n.t.siteName}</title>
</svelte:head>

<AppShell
  bundle={p.bundle}
  channel={ch}
  locale={loc}
  activeNav="dialogue"
  requiresDialogue
  onChannelSwitch={switchChannel}
>
  <span class="sr-only" role="status" aria-live="polite">{liveAnn}</span>
  <div
    class={cn("flex flex-col gap-5", d.is_bounded && minimapLines.length > 0 && "lg:pr-8 2xl:pr-0")}
  >
    {@render collectionHeader()}
    {#if d.is_bounded}{@render boundedView()}{:else}{@render poolView()}{/if}
  </div>
  {#if HistoryDrawerComp}
    <HistoryDrawerComp
      target={historyTarget}
      versions={p.versions}
      shortSha={p.bundle.short_sha}
      onClose={() => (historyTarget = null)}
    />
  {/if}
  <sh.AnchoredPopover
    bind:this={headerToolsPop}
    align="end"
    showClose
    title={cm.filters}
    ariaLabel={cm.filters}
    headerClass="px-2"
    class="w-56 max-w-[calc(100dvw-1rem)] p-1.5"
  >
    {#snippet children(_t: "tools", { close })}
      <div class="flex flex-col gap-0.5 text-xs">
        <button
          type="button"
          data-popover-action=""
          aria-pressed={showTechIds}
          onclick={() => (showTechIds = !showTechIds)}
          class={POP_ROW}
        >
          <Ic.Hash class="size-3.5 shrink-0 text-muted-foreground" />
          <span class="flex-1">{rt.showTechIds}</span>
          {#if showTechIds}<Ic.Check class="size-3.5 shrink-0 text-primary" />{/if}
        </button>
        {#if (col.line_count ?? 0) > 0 || (d.subtitle_count ?? 0) > 0}
          <sh.AppLink
            href={searchHref({ collection_id: cid })}
            onclick={() => close(false)}
            class={POP_ROW}
          >
            <Ic.Search class="size-3.5 shrink-0 text-muted-foreground" />
            <span>{rt.searchInCollection}</span>
          </sh.AppLink>
        {/if}
      </div>
    {/snippet}
  </sh.AnchoredPopover>
  <sh.AnchoredPopover
    bind:this={stickyToolsPop}
    align="end"
    showClose
    title={cm.filters}
    ariaLabel={cm.filters}
    class="w-72 max-w-[calc(100dvw-1rem)] p-3"
  >
    {#snippet children(mode: "bounded" | "pool", { close })}
      {const isPool = $derived(mode === "pool")}
      {const activeSpk = $derived(
        isPool
          ? poolSpeaker
          : hasSpSpot && spStep.selected.length === 1
            ? spStep.selected[0]!
            : null,
      )}
      <div class="flex flex-col gap-2.5 text-xs">
        {#if !isPool && (hasSpSpot || (hasCueSpot && isRedVoice))}
          {@render filterCheck(
            filterMatch,
            rt.filterMatchingConvs,
            (v) => (filterMatch = v),
            "min-h-9 w-full",
          )}
        {/if}
        {#if activeSpk !== null}
          <sh.AppLink
            href={searchHref({ secondary_locale: secLoc, speaker_name: activeSpk })}
            onclick={() => close(false)}
            class={POP_ROW}
          >
            <Ic.Search class="size-3.5 shrink-0 text-muted-foreground" />
            <span>{i18n.t.search.searchInAllText}</span>
          </sh.AppLink>
        {/if}
        {#if q.changes}
          {const hasAbove = $derived(
            isPool ? poolSpeaker !== null : hasSpSpot || (hasCueSpot && isRedVoice),
          )}
          <div class={cn("flex flex-col gap-2", hasAbove && "border-t border-border-subtle pt-2")}>
            <div class="ui-row-sm">
              <span class="inline-flex items-center gap-1 font-semibold text-foreground">
                <Ic.FileDiff class="size-3.5 text-diff-mod-foreground" />{rt.changesBarTitle}
              </span>
              {#each chgBadges(isPool) as b, i (i)}
                <span class="ui-badge py-0.5" data-tone={b.tone}>{b.text}</span>
              {/each}
              {#if isPool && p.pool_page?.changes_only && poolSpeaker === null}
                <span class="ui-meta-xs">
                  {cnt(rt.poolChangedConvsCount, p.pool_page.total_conversations)}
                </span>
              {/if}
            </div>
            {#if !isPool}
              {@render filterCheck(
                filterChg,
                rt.changesFilterConvs,
                (v) => (filterChg = v),
                "min-h-9 w-full",
              )}
            {/if}
            {@render sh.diffToggle(diffMode, (next) => (diffMode = next), { class: "w-full" })}
            <button
              type="button"
              onclick={() => (
                close(false),
                navCol(isPool ? { changes: false, page: 1 } : { changes: false })
              )}
              class="ui-btn w-full"
            >
              <Ic.X class="size-3.5" />{rt.exitChangesMode}
            </button>
          </div>
        {/if}
      </div>
    {/snippet}
  </sh.AnchoredPopover>
  <SpeakerActionPopover
    bind:this={speakerPop}
    selectedSpeakers={d.is_bounded ? spStep.selectedSet : poolSelSet}
    onToggleSpotlight={(name, t) =>
      d.is_bounded
        ? void toggleSpot(
            "speaker",
            name,
            "inline-popover",
            t.convKey !== undefined && t.nodeId !== undefined
              ? { convKey: t.convKey, nodeId: t.nodeId }
              : null,
          )
        : togglePoolSpeaker(name)
    }
  />
  <LineActionPopover bind:this={linePop} copiedId={clip.copiedId} />
  <VoiceRefsList
    asPopover
    bind:this={voicePop}
    copiedId={clip.copiedId}
    onCopyPath={(id, val) => void clip.copy(id, val)}
    {...voiceProps}
  />
</AppShell>
