<script lang="ts" module>
  import type { FlatScriptLine } from "@/lib/dialogue-script.ts";

  export type SpeakerToggleOrigin = "cast-sidebar" | "cast-drawer" | "inline-popover" | "chip";
  export interface SpeakerMatchAnchor {
    readonly convKey: string;
    readonly nodeId: number;
  }
  export interface SpeakerToggleTransition {
    readonly nextSpeakers: readonly string[];
    readonly isFirstHighlight: boolean;
    readonly shouldAutoScroll: boolean;
    readonly shouldCloseMobileDrawer: boolean;
    readonly shouldSyncMatchToAnchor: boolean;
    readonly removedSpeaker: string | null;
  }
  export type ChangeJumpTarget =
    | { readonly kind: "line"; readonly convKey: string; readonly nodeId: number }
    | { readonly kind: "subtitle"; readonly domId: string };
  export interface SpeakerChangeLandingTarget {
    readonly matchIdx: number;
    readonly changeIdx: number | null;
    readonly match: FlatScriptLine;
  }

  export function resolveSpeakerToggleTransition(
    current: readonly string[],
    name: string,
    origin: SpeakerToggleOrigin,
  ): SpeakerToggleTransition {
    const removing = current.includes(name);
    const first = !removing && !current.length;
    return {
      nextSpeakers: removing ? current.filter((s) => s !== name) : [...current, name],
      isFirstHighlight: first,
      shouldAutoScroll: first && (origin === "cast-sidebar" || origin === "cast-drawer"),
      shouldCloseMobileDrawer: first && origin === "cast-drawer",
      shouldSyncMatchToAnchor: first && origin === "inline-popover",
      removedSpeaker: removing ? name : null,
    };
  }

  export function resolveSpeakerChangeLandingTarget(
    matches: readonly FlatScriptLine[],
    changes: readonly ChangeJumpTarget[],
  ): SpeakerChangeLandingTarget | null {
    if (!matches.length) return null;
    const ci = matches.findIndex((item) => item.changeKind !== null);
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

  export function resolveSpeakerMatchIndex(
    matches: readonly Pick<FlatScriptLine, "convKey" | "nodeId">[],
    anchor: SpeakerMatchAnchor | null | undefined,
  ): number {
    return anchor
      ? Math.max(
          0,
          matches.findIndex((m) => m.convKey === anchor.convKey && m.nodeId === anchor.nodeId),
        )
      : 0;
  }
</script>

<script lang="ts">
  import { router } from "@inertiajs/svelte";
  import ArrowDown from "@lucide/svelte/icons/arrow-down";
  import ArrowLeft from "@lucide/svelte/icons/arrow-left";
  import ArrowRight from "@lucide/svelte/icons/arrow-right";
  import Calendar from "@lucide/svelte/icons/calendar";
  import ChevronLeft from "@lucide/svelte/icons/chevron-left";
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import EyeOff from "@lucide/svelte/icons/eye-off";
  import FileDiff from "@lucide/svelte/icons/file-diff";
  import Film from "@lucide/svelte/icons/film";
  import Hash from "@lucide/svelte/icons/hash";
  import Layers from "@lucide/svelte/icons/layers";
  import PanelRightOpen from "@lucide/svelte/icons/panel-right-open";
  import Search from "@lucide/svelte/icons/search";
  import Tag from "@lucide/svelte/icons/tag";
  import Volume2 from "@lucide/svelte/icons/volume-2";
  import X from "@lucide/svelte/icons/x";
  import { onDestroy, tick, untrack } from "svelte";
  import type { Attachment } from "svelte/attachments";

  import AppShell from "@/components/AppShell.svelte";
  import BoundedNavPanel from "@/components/dialogue/BoundedNavPanel.svelte";
  import { buildChapterLabel, localeToHtmlLang } from "@/components/dialogue/dialogue-ui.ts";
  import DialogueLineActions from "@/components/dialogue/DialogueLineActions.svelte";
  import PlayscriptConversation from "@/components/dialogue/PlayscriptConversation.svelte";
  import PoolSpeakersPanel from "@/components/dialogue/PoolSpeakersPanel.svelte";
  import RedactedTalksSection from "@/components/dialogue/RedactedTalksSection.svelte";
  import SpeakerActionPopover from "@/components/dialogue/SpeakerActionPopover.svelte";
  import VerticalMinimap from "@/components/dialogue/VerticalMinimap.svelte";
  import VoicedCount from "@/components/dialogue/VoicedCount.svelte";
  import VoiceRefsPopover, {
    type VoiceMenuController,
  } from "@/components/dialogue/VoiceRefsPopover.svelte";
  import DiffView from "@/components/search/DiffView.svelte";
  import KeyHistoryDrawer, {
    type HistoryTarget,
  } from "@/components/search/KeyHistoryDrawer.svelte";
  import PaginationBar from "@/components/search/PaginationBar.svelte";
  import {
    AppLink,
    BreadcrumbNav,
    DiffViewToggle,
    EmptyState,
    ErrorAlert,
    LocaleSwitcher,
    SecondaryLocaleToggle,
    StatusBadge,
    type BreadcrumbItem,
    type DiffViewMode,
  } from "@/components/shared";
  import { Badge } from "@/components/ui/badge";
  import { Button } from "@/components/ui/button";
  import type {
    ConversationView,
    DialogueCollectionPageProps,
    RedactedTalkView,
    SubtitleView,
  } from "@/generated/types";
  import * as script from "@/lib/dialogue-script.ts";
  import * as dlgUrl from "@/lib/dialogue-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import * as searchUrl from "@/lib/search-url.ts";
  import type { DiffBlock } from "@/lib/text-render.ts";
  import { ClipboardCopy, SpotlightStepper } from "@/lib/ui.svelte.ts";
  import { cn } from "@/lib/utils.ts";
  import { VoiceAudioController } from "@/lib/voice-audio.svelte.ts";

  type HighlightSource = "hash" | "speaker" | "change" | "jump" | null;
  type ActiveHighlight =
    | { kind: "line"; key: string; speaker: string | null; source: HighlightSource }
    | { kind: "redacted"; key: string; cueKey: string | null; source: HighlightSource }
    | { kind: "subtitle"; domId: string; source: HighlightSource }
    | null;
  interface ScrollOpts {
    highlight?: boolean;
    focus?: boolean;
    source?: HighlightSource;
    speakerName?: string | null;
    cueKey?: string | null;
    autoOpen?: boolean;
  }

  const STICKY_BAR =
    "flex flex-wrap items-center justify-between gap-2 rounded-xl border bg-card/95 px-3.5 text-xs shadow-sm backdrop-blur-md";
  const SCROLL_ANCHOR = "scroll-mt-[calc(var(--sticky-header-offset)+5rem)] outline-none";
  const SECTION_DIV =
    "flex flex-wrap items-baseline justify-between gap-2 border-b border-border-subtle pb-1.5";
  const TOOLBAR_BTN = "archival-action h-8 gap-1.5 rounded-lg";
  const SUB_BODY = "text-sm leading-relaxed whitespace-pre-wrap text-foreground";

  let p: DialogueCollectionPageProps = $props();
  const q = $derived(p.state);
  const d = $derived(p.detail);
  const col = $derived(d.collection);
  const cid = $derived(col.collection_id);
  const dt = $derived(i18n.t.dialogue);
  const rt = $derived(dt.reader);
  const rdt = $derived(dt.redacted);
  const bt = $derived(dt.browse);
  const cdt = $derived(i18n.t.changelog.dialogue);

  const ch = $derived(q.channel);
  const loc = $derived(q.locale);
  const secLoc = $derived(q.secondary_locale);
  const counterpart = $derived<searchUrl.Locale>(loc === "CHS" ? "EN" : "CHS");
  const primaryLang = $derived(localeToHtmlLang(loc));
  const secondaryLang = $derived(secLoc ? localeToHtmlLang(secLoc) : "en");
  const chVer = $derived(ch === "BETA" ? p.bundle.latest_beta : p.bundle.latest_rel);
  const redactedLines = $derived(col.redacted_line_count ?? 0);
  const activeView = $derived<dlgUrl.DialogueCollectionView>(
    !d.is_bounded && q.view === "redacted" && redactedLines > 0 ? "redacted" : "conversations",
  );
  const voiceCues = $derived(d.redacted_voice_cues ?? []);
  const isFullyRedacted = $derived(redactedLines > 0 && (col.line_count ?? 0) === 0);
  const hasVoiceCues = $derived(d.is_bounded && voiceCues.length > 0);
  const isRedactedVoiceMode = $derived(hasVoiceCues && isFullyRedacted);
  const speakers = $derived(d.speakers ?? []);
  const questContent = $derived(
    p.bounded_content?.content_kind === "quest" ? p.bounded_content : null,
  );
  const flatContent = $derived(
    p.bounded_content && p.bounded_content.content_kind !== "quest" ? p.bounded_content : null,
  );

  const scopeKey = $derived(`${ch}:${cid}:${loc}`);
  const changesScopeKey = $derived(`${ch}:${cid}:${q.changes}`);
  const poolScopeKey = $derived(`${ch}:${cid}:${activeView}:${q.page}`);

  let showTechIds = $state(false);
  let diffDisplayMode = $state<DiffViewMode>("diff");
  let desktopPanelOpen = $derived(secLoc === null);
  let mobilePanelOpen = $state(false);

  const speakerStepper = $derived.by(
    () => (void scopeKey, new SpotlightStepper<string>(q.speaker ? [q.speaker] : [])),
  );
  const cueStepper = $derived.by(() => {
    void ch;
    void cid;
    const res = script.resolveVoiceCueParam(
      untrack(() => voiceCues),
      q.cue ?? null,
    );
    return new SpotlightStepper<string>(res !== null ? [res] : []);
  });
  const changeStepper = $derived.by(() => (void changesScopeKey, new SpotlightStepper<string>()));

  let filterMatchingConvs = $derived.by(() => (void scopeKey, false));
  let filterChangedConvs = $derived.by(() => (void changesScopeKey, false));
  let highlight = $derived.by<ActiveHighlight>(() => (void scopeKey, null));
  let historyTarget = $state<HistoryTarget | null>(null);
  let liveAnnouncement = $state("");
  let poolJumpInput = $derived(q.node !== null ? String(q.node) : "");
  let poolJumpError = $derived.by<string | null>(() => (void ch, void cid, void q.node, null));
  let activeVoiceCueKey = $derived.by<string | null>(() => (void poolScopeKey, null));
  let scriptContainer = $state<HTMLElement | null>(null);
  let speakerPopover = $state<SpeakerActionPopover | null>(null);
  let voicePopover = $state<VoiceRefsPopover | null>(null);

  let scrollOpId = 0;
  let speakerToggleOpId = 0;
  let lastLandedKey: string | null = null;
  let lastVoiceScopeKey: string | null = null;
  let destroyed = false;

  const clipboard = new ClipboardCopy();
  const voicePlayer = new VoiceAudioController({
    getVoiceConfig: () => p.voice_config ?? null,
    getVoiceAudio: () => p.voice_audio ?? {},
    getLocale: () => loc,
  });
  const voiceProps = $derived({
    voiceConfig: p.voice_config ?? null,
    voiceAudio: p.voice_audio ?? {},
    voicePlayer,
  });
  const panelProps = $derived({
    desktopOpen: desktopPanelOpen,
    mobileOpen: mobilePanelOpen,
    onCloseDesktop: () => (desktopPanelOpen = false),
    onCloseMobile: () => (mobilePanelOpen = false),
  });
  const voiceMenu: VoiceMenuController = {
    open: (t, target, kb) => voicePopover?.open(t, target, kb),
    preview: (t, target) => voicePopover?.preview(t, target),
    scheduleClose: (t, rel) => voicePopover?.scheduleClose(t, rel),
  };

  $effect(() => {
    const key = `${poolScopeKey}:${q.node ?? ""}`;
    if (lastVoiceScopeKey !== null && lastVoiceScopeKey !== key) voicePlayer.stop();
    lastVoiceScopeKey = key;
  });
  onDestroy(() => ((destroyed = true), voicePlayer.dispose(), clipboard.dispose()));

  const colUrl = (opts: Parameters<typeof dlgUrl.buildDialogueCollectionUrl>[1] = {}, id = cid) =>
    dlgUrl.buildDialogueCollectionUrl(id, {
      channel: ch,
      locale: loc,
      secondaryLocale: secLoc,
      ...opts,
    });
  const searchHref = (extra: Partial<Parameters<typeof searchUrl.createDefaultSearchState>[0]>) =>
    searchUrl.buildTextSearchUrl(
      searchUrl.createDefaultSearchState({ channel: ch, locale: loc, ...extra }),
    );
  const copyAbs = (id: string, rel: string) =>
    void clipboard.copy(
      id,
      typeof window !== "undefined" ? new URL(rel, window.location.origin).toString() : rel,
    );

  const displayTitle = $derived(dlgUrl.getCollectionDisplayTitle(col, i18n.t));
  const poolDesc = $derived(d.is_bounded ? null : dlgUrl.getPoolDescription(cid, i18n.t));
  const pageReset = $derived(
    dlgUrl.shouldResetPoolPageOnViewSwitch(
      d.is_bounded,
      activeView === "conversations" && q.changes,
      q.node,
    )
      ? { page: 1 }
      : {},
  );
  const anyFilter = $derived(filterMatchingConvs || filterChangedConvs);

  const fmtChange = (tone: "add" | "mod", n: number, pre = "") => ({
    tone,
    text: `${pre}${i18n.count(tone === "add" ? cdt.addedLinesShort : cdt.modifiedLinesShort, n)}`,
  });
  const changeBadgesFor = (isPool: boolean) => {
    if (!isPool)
      return flattened
        ? [fmtChange("add", flattened.addedCount), fmtChange("mod", flattened.modifiedCount)]
        : [];
    const out: { tone: "add" | "mod"; text: string }[] = [];
    const add = (tone: "add" | "mod", n?: number | null, pre = "") => {
      if ((n ?? 0) > 0) out.push(fmtChange(tone, n!, pre));
    };
    if ((d.changelog_new_line_count ?? 0) > 0) add("add", d.changelog_new_line_count);
    else if (secLoc) add("add", d.secondary_changelog_new_line_count, `${secLoc} `);
    add("mod", d.changelog_modified_line_count);
    if (secLoc) add("mod", d.secondary_changelog_modified_line_count, `${secLoc} `);
    return out;
  };
  const viewChangesSummary = $derived(
    i18n.fmt(rt.viewChangesPill, {
      summary: changeBadgesFor(true)
        .map((b) => b.text)
        .join(" · "),
    }),
  );
  const counterpartSummary = $derived(
    (
      [
        ["add", d.counterpart_changelog_new_line_count],
        ["mod", d.counterpart_changelog_modified_line_count],
      ] as const
    )
      .filter(([, n]) => (n ?? 0) > 0)
      .map(([t, n]) => fmtChange(t, n!).text)
      .join(" · "),
  );

  const flattened = $derived(
    p.bounded_content ? script.flattenBoundedScript(p.bounded_content) : null,
  );
  const flattenedRedacted = $derived(
    p.bounded_content && redactedLines > 0
      ? script.flattenRedactedScript(p.bounded_content, flattened?.steps ?? [])
      : null,
  );
  const allBoundedRedacted = $derived(
    questContent
      ? [
          ...(flattened?.steps ?? []).flatMap((s) => s.redactedTalks),
          ...(questContent.unattached_redacted_talks ?? []),
        ]
      : (flatContent?.redacted_talks ?? []),
  );
  const redactedSig = $derived(allBoundedRedacted.map((t) => t.redacted_talk_id).join(","));
  let openRedactedIds = $derived.by(
    () => (
      void redactedSig,
      untrack(() =>
        allBoundedRedacted
          .filter((t) =>
            script.shouldInitiallyExpandRedactedTalk(
              t,
              allBoundedRedacted.length,
              script.DEFAULT_REDACTED_AUTO_EXPAND_LIMIT,
            ),
          )
          .map((t) => t.redacted_talk_id),
      )
    ),
  );
  const openRedactedSet = $derived(new Set(openRedactedIds));
  const cueLabelByKey = $derived(
    new Map(voiceCues.map((c) => [script.voiceCueKey(c), script.formatVoiceCueLabel(c)] as const)),
  );
  const voiceCueColors = $derived(
    script.assignVoiceCueColors(voiceCues, cueStepper.selected, cueStepper.hovered),
  );
  const speakerColors = $derived(
    script.assignSpeakerColors(speakers, speakerStepper.selected, speakerStepper.hovered),
  );

  const redView = $derived.by(() => {
    const talks =
      !isRedactedVoiceMode && anyFilter
        ? []
        : allBoundedRedacted.filter(
            (t) =>
              !isRedactedVoiceMode ||
              !filterMatchingConvs ||
              !cueStepper.active ||
              script.redactedTalkMatchesAnyVoiceCue(t, cueStepper.selectedSet),
          );
    const ids = new Set(talks.map((t) => t.redacted_talk_id));
    const openCount = talks.filter((t) => openRedactedSet.has(t.redacted_talk_id)).length;
    const lines = flattenedRedacted
      ? flattenedRedacted.lines.filter((l) => ids.has(l.redactedTalkId))
      : [];
    const cueMatches = cueStepper.active
      ? lines.filter((l) => l.cueKeys.some((k) => cueStepper.has(k)))
      : [];
    return {
      talks,
      ids,
      openCount,
      allOpen: talks.length > 0 && openCount === talks.length,
      lines,
      cueMatches,
    };
  });

  const effHl = $derived.by(() => {
    const h = highlight;
    const lineKey =
      h?.kind === "line" &&
      (h.source !== "speaker" ||
        (speakerStepper.active && (h.speaker === null || speakerStepper.has(h.speaker)))) &&
      (h.source !== "change" || q.changes)
        ? h.key
        : null;
    const redactedKey =
      h?.kind === "redacted" &&
      (h.source !== "speaker" ||
        (cueStepper.active && (h.cueKey === null || cueStepper.has(h.cueKey))))
        ? h.key
        : null;
    const subtitleId =
      h?.kind === "subtitle" && (h.source !== "change" || q.changes) ? h.domId : null;
    return { lineKey, redactedKey, subtitleId };
  });

  const visibleConvKeys = $derived.by(() => {
    const all = questContent
      ? [
          ...(flattened?.steps ?? []).flatMap((s) => s.conversations),
          ...(questContent.unattached_conversations ?? []),
        ]
      : (flatContent?.conversations ?? []);
    return new Set(
      all
        .filter((conv) => {
          const lines = conv.lines ?? [];
          return (
            (!filterMatchingConvs ||
              !speakerStepper.active ||
              lines.some((l) => l.speaker_name != null && speakerStepper.has(l.speaker_name))) &&
            (!filterChangedConvs ||
              !q.changes ||
              lines.some((l) => script.resolveLineChangeKind(l) !== null))
          );
        })
        .map((c) => c.conversation_key),
    );
  });
  const visibleLines = $derived(
    flattened ? flattened.lines.filter((i) => visibleConvKeys.has(i.convKey)) : [],
  );
  const visibleSpeakerMatches = $derived(
    speakerStepper.active
      ? visibleLines.filter(
          (i) => i.line.speaker_name != null && speakerStepper.has(i.line.speaker_name),
        )
      : [],
  );
  const visibleChangeTargets = $derived<readonly ChangeJumpTarget[]>(
    !q.changes
      ? []
      : [
          ...visibleLines
            .filter((i) => i.changeKind !== null)
            .map((i) => ({ kind: "line" as const, convKey: i.convKey, nodeId: i.nodeId })),
          ...(!(filterMatchingConvs && speakerStepper.active)
            ? (flattened?.changedSubtitles ?? []).map((s) => ({
                kind: "subtitle" as const,
                domId: s.domId,
              }))
            : []),
        ],
  );

  const hasBoundedNav = $derived(
    speakers.length > 0 ||
      isRedactedVoiceMode ||
      (flattened?.outline.length ?? 0) > 0 ||
      flattened?.unattachedSummary != null,
  );
  const navPanelLabel = $derived(
    i18n.count(
      isRedactedVoiceMode ? rt.navPanelOpenVoiceCues : rt.navPanelOpen,
      isRedactedVoiceMode ? voiceCues.length : (d.speaker_count ?? speakers.length),
    ),
  );
  const activeMinimapModel = $derived(
    isRedactedVoiceMode
      ? script.buildRedactedMinimapModel(
          redView.lines,
          voiceCueColors,
          cueStepper.selectedSet,
          cueStepper.hovered,
        )
      : script.buildMinimapModel(
          visibleLines,
          speakerColors,
          speakerStepper.selectedSet,
          speakerStepper.hovered,
          q.changes,
        ),
  );
  const activeMinimapLines = $derived<readonly script.MinimapLineEntry[]>(
    isRedactedVoiceMode ? redView.lines : visibleLines,
  );
  const targetVisibleIndex = $derived.by(() => {
    const idx = isRedactedVoiceMode
      ? effHl.redactedKey
        ? redView.lines.findIndex((i) => i.domKey === effHl.redactedKey)
        : -1
      : effHl.lineKey
        ? visibleLines.findIndex((i) => `${i.convKey}#${i.nodeId}` === effHl.lineKey)
        : -1;
    return idx >= 0 ? idx : null;
  });

  const poolConvs = $derived(
    p.pool_window ? (p.pool_window.conversations ?? []) : (p.pool_page?.conversations ?? []),
  );
  const activeVoiceCue = $derived(
    activeVoiceCueKey
      ? (voiceCues.find((c) => script.voiceCueKey(c) === activeVoiceCueKey) ?? null)
      : null,
  );
  const visiblePoolRedacted = $derived(
    activeVoiceCue
      ? (p.redacted_page?.talks ?? []).filter((t) =>
          script.redactedTalkMatchesVoiceCue(t, activeVoiceCue),
        )
      : (p.redacted_page?.talks ?? []),
  );
  const poolEmptyState = $derived(
    dlgUrl.resolvePoolEmptyState({
      visibleConversations: poolConvs.length,
      poolPage: p.pool_page,
      hasPoolWindow: p.pool_window !== null,
      changes: q.changes,
      page: q.page,
    }),
  );
  const poolDuplicateNodeIds = $derived(script.findDuplicateConversationNodeIds(poolConvs));
  const poolTabs = $derived.by(() => {
    const tc = d.redacted_talk_count ?? p.redacted_page?.total_talks ?? 0;
    const redCount =
      tc > 0
        ? i18n.fmt(rdt.talksSummary, { talks: i18n.num(tc), lines: i18n.num(redactedLines) })
        : i18n.count(rt.redactedBadge, redactedLines);
    return [
      [
        "conversations",
        colUrl({ limit: q.limit }),
        rdt.tabConversations,
        i18n.num(col.conversation_count ?? 0),
        "bg-primary font-semibold text-primary-foreground",
      ],
      [
        "redacted",
        colUrl({ view: "redacted", limit: q.limit }),
        rdt.tabRedacted,
        redCount,
        "border border-warning-border bg-warning font-semibold text-warning-foreground",
      ],
    ] as const;
  });

  const poolEmpty = $derived.by(() => {
    const outTitle = i18n.fmt(rt.poolPageOutOfRangeTitle, { page: i18n.num(q.page) });
    if (activeView === "redacted") {
      const rp = p.redacted_page;
      if (rp && !rp.talks?.length && rp.total_talks > 0 && q.page > 1)
        return {
          title: outTitle,
          message: i18n.count(rdt.poolRedactedHeading, rp.total_talks),
          actionLabel: rt.poolBackToFirstPage,
          actionHref: colUrl({ view: "redacted", page: 1, limit: q.limit }),
        };
      if (!rp?.talks?.length)
        return {
          message: rdt.poolRedactedEmpty,
          actionLabel: rdt.backToConversations,
          actionHref: colUrl({ limit: q.limit }),
        };
      return activeVoiceCue && !visiblePoolRedacted.length
        ? {
            message: bt.emptyResults,
            actionLabel: rdt.clearCueFilter,
            onAction: () => (activeVoiceCueKey = null),
          }
        : null;
    }
    if (poolEmptyState === "non_empty") return null;
    if (poolEmptyState === "no_changes") return "no_changes" as const;
    if (poolEmptyState === "out_of_range" && p.pool_page)
      return {
        title: outTitle,
        message: i18n.fmt(rt.poolPageOutOfRangeBody, {
          total: i18n.num(p.pool_page.total_conversations),
        }),
        actionLabel: rt.poolBackToFirstPage,
        actionHref: colUrl({ changes: q.changes, page: 1, limit: q.limit }),
      };
    return isFullyRedacted ? ("hidden" as const) : { message: rt.noDialogueContent };
  });

  function poolStepHref(dir: "earlier" | "later"): string | null {
    const w = p.pool_window;
    const isPrev = dir === "earlier";
    if (!w || (isPrev ? w.start_seq_idx <= 0 : w.end_seq_idx + 1 >= w.total_conversations))
      return null;
    const edge =
      col.kind !== "talk_type" && q.radius > 0
        ? (isPrev ? w.conversations?.[0] : w.conversations?.at(-1))?.lines?.[0]
        : null;
    const page = Math.floor((isPrev ? w.start_seq_idx - 1 : w.end_seq_idx + 1) / q.limit) + 1;
    return edge
      ? colUrl({
          changes: q.changes,
          node: edge.dialog_node_id,
          radius: q.radius,
          hash: `node-${edge.dialog_node_id}`,
        })
      : colUrl({ changes: q.changes, page, limit: q.limit });
  }

  const localizedPoolError = $derived(
    poolJumpError ??
      (p.error !== null && !d.is_bounded && q.node !== null && p.pool_window === null
        ? i18n.fmt(rt.poolNodeNotFound, { node: q.node })
        : p.error),
  );

  const breadcrumbs = $derived.by<readonly BreadcrumbItem[]>(() => {
    const root: BreadcrumbItem = {
      label: dt.chapterPage.breadcrumbRoot,
      href: dlgUrl.buildDialogueIndexUrl({ channel: ch, locale: loc }),
    };
    if (d.chapter) {
      const prim =
        buildChapterLabel(d.chapter.num, d.chapter.title) ||
        i18n.fmt(bt.untitledChapter, { id: d.chapter.chapter_id });
      const sec = secLoc
        ? buildChapterLabel(d.secondary_chapter_num, d.secondary_chapter_title)
        : "";
      return [
        root,
        {
          label: sec ? `${prim} / ${sec}` : prim,
          href: dlgUrl.buildDialogueChapterUrl(d.chapter.chapter_id, loc, ch),
          lang: !sec && (d.chapter.title || d.chapter.num) ? primaryLang : undefined,
        },
      ];
    }
    const { tab, sub } = dlgUrl.getParentTabForCollection(cid, col.kind);
    return [
      root,
      {
        label: d.is_bounded ? dlgUrl.getCollectionKindLabel(col.kind, i18n.t) : dt.tabs.pools,
        href: dlgUrl.buildDialogueIndexUrl({ channel: ch, tab, sub, locale: loc }),
      },
    ];
  });

  const adjacentNav = $derived.by(() => {
    const src = d.chapter?.prev_quest_id || d.chapter?.next_quest_id ? d.chapter : d.series_ref;
    if (!src || (!src.prev_quest_id && !src.next_quest_id)) return null;
    const sr = src === d.series_ref ? d.series_ref : null;
    return {
      prevId: src.prev_quest_id ?? null,
      nextId: src.next_quest_id ?? null,
      prevLabel: sr ? rt.prevSeriesQuest : rt.prevQuest,
      nextLabel: sr ? rt.nextSeriesQuest : rt.nextQuest,
      seriesId: sr?.series_id ?? null,
      counter: sr
        ? i18n.fmt(rt.stepCounter, { current: (sr.seq_idx ?? 0) + 1, total: sr.quest_count ?? 0 })
        : null,
    };
  });

  const subtitleMatchesFilters = (sub: SubtitleView) =>
    !(filterMatchingConvs && speakerStepper.active) &&
    (!filterChangedConvs || !q.changes || script.resolveSubtitleChangeKind(sub) !== null);
  const filterVisibleRedacted = (talks: readonly RedactedTalkView[]) =>
    isRedactedVoiceMode
      ? talks.filter((t) => redView.ids.has(t.redacted_talk_id))
      : !anyFilter
        ? talks
        : [];

  const boundedDisplay = $derived.by(() => {
    const steps = flattened?.steps ?? [];
    const unattachedConvs = (questContent?.unattached_conversations ?? []).filter((c) =>
      visibleConvKeys.has(c.conversation_key),
    );
    const unattachedSubs = (questContent?.unattached_subtitles ?? []).filter(
      subtitleMatchesFilters,
    );
    const unattachedRedacted = filterVisibleRedacted(questContent?.unattached_redacted_talks ?? []);
    const hasStep = steps.some((step) =>
      !step.hasContent
        ? !anyFilter
        : step.conversations.some((c) => visibleConvKeys.has(c.conversation_key)) ||
          step.subtitles.some(subtitleMatchesFilters) ||
          filterVisibleRedacted(step.redactedTalks).length > 0,
    );
    const flatConvs = (flatContent?.conversations ?? []).filter((c) =>
      visibleConvKeys.has(c.conversation_key),
    );
    const flatRedacted = filterVisibleRedacted(flatContent?.redacted_talks ?? []);
    const unattachedLines = unattachedConvs.reduce(
      (a, c) => a + (c.lines?.length ?? c.line_count ?? 0),
      0,
    );
    const isEmpty =
      !isFullyRedacted &&
      (!p.bounded_content ||
        (questContent
          ? !hasStep &&
            !unattachedConvs.length &&
            !unattachedSubs.length &&
            !unattachedRedacted.length
          : !flatConvs.length && !flatRedacted.length));
    return {
      steps,
      unattachedConvs,
      unattachedLines,
      unattachedSubs,
      unattachedRedacted,
      flatConvs,
      flatRedacted,
      isEmpty,
    };
  });

  const clearHighlight = (expected?: HighlightSource) => {
    if (expected === undefined || highlight?.source === expected) highlight = null;
  };
  const clearSpotlight = (kind: "speaker" | "cue") => {
    speakerToggleOpId += 1;
    (kind === "speaker" ? speakerStepper : cueStepper).clear();
    filterMatchingConvs = false;
    clearHighlight("speaker");
  };
  const handleRedactedToggle = (talkId: number, isOpen: boolean) => {
    if (openRedactedSet.has(talkId) !== isOpen) {
      openRedactedIds = isOpen
        ? [...openRedactedIds, talkId]
        : openRedactedIds.filter((id) => id !== talkId);
    }
  };
  const toggleAllRedacted = () => {
    const ids = redView.talks.map((t) => t.redacted_talk_id);
    openRedactedIds = redView.allOpen
      ? openRedactedIds.filter((id) => !new Set(ids).has(id))
      : [...new Set([...openRedactedIds, ...ids])];
  };

  async function scrollToTarget(
    find: () => HTMLElement | null,
    opts: {
      block?: "center" | "start";
      focus?: boolean;
      unfilter?: boolean | "if-missing";
      openRedactedId?: number;
      waitTick?: boolean;
      onFound?: (el: HTMLElement) => void;
    } = {},
  ): Promise<boolean> {
    const opId = ++scrollOpId;
    let needTick = opts.waitTick ?? false;
    if (opts.unfilter === true && anyFilter) {
      filterMatchingConvs = filterChangedConvs = false;
      needTick = true;
    }
    if (opts.openRedactedId !== undefined && !openRedactedSet.has(opts.openRedactedId)) {
      openRedactedIds = [...openRedactedIds, opts.openRedactedId];
      needTick = true;
    }
    if (needTick) await tick();
    if (typeof document === "undefined" || opId !== scrollOpId) return false;
    let el = find();
    if (!el && opts.unfilter === "if-missing" && anyFilter) {
      filterMatchingConvs = filterChangedConvs = false;
      await tick();
      if (opId !== scrollOpId) return false;
      el = find();
    }
    if (!el) return false;
    opts.onFound?.(el);
    await script.scrollElementIntoViewAsync(el, {
      behavior: "smooth",
      block: opts.block ?? "center",
    });
    if (opId !== scrollOpId) return false;
    if (opts.focus) el.focus({ preventScroll: true });
    return true;
  }

  function scrollToRedactedLine(line: script.FlatRedactedLine, opts: ScrollOpts = {}) {
    const autoOpen = opts.autoOpen ?? true;
    const sel =
      autoOpen || openRedactedSet.has(line.redactedTalkId)
        ? `[data-redacted-dom-key="${CSS.escape(line.domKey)}"]`
        : `[data-redacted-talk-details="${line.redactedTalkId}"]`;
    return scrollToTarget(() => (scriptContainer ?? document).querySelector<HTMLElement>(sel), {
      focus: opts.focus,
      unfilter: !redView.ids.has(line.redactedTalkId),
      openRedactedId: autoOpen ? line.redactedTalkId : undefined,
      onFound: () => {
        if (!(opts.highlight ?? true)) return;
        highlight = {
          kind: "redacted",
          key: line.domKey,
          cueKey: opts.cueKey ?? line.primaryCueKey,
          source: opts.source ?? null,
        };
        liveAnnouncement = i18n.fmt(rt.targetNodeHighlighted, { node: line.nodeId });
      },
    });
  }

  function scrollToLine(convKey: string | null, nodeId: number, opts: ScrollOpts = {}) {
    const find = () => {
      const root: HTMLElement | Document = scriptContainer ?? document;
      const byConv = convKey
        ? root.querySelector<HTMLElement>(
            `[data-conv-key="${CSS.escape(convKey)}"][data-node-id="${nodeId}"]`,
          )
        : null;
      return byConv ?? root.querySelector<HTMLElement>(`[data-node-id="${nodeId}"]`);
    };
    const hidden =
      d.is_bounded &&
      !visibleLines.some((i) => i.nodeId === nodeId && (!convKey || i.convKey === convKey));
    return scrollToTarget(find, {
      focus: opts.focus,
      unfilter: hidden,
      onFound: (el) => {
        const resolved = el.dataset.convKey ?? convKey;
        if (!(opts.highlight ?? true) || !resolved) return;
        highlight = {
          kind: "line",
          key: `${resolved}#${nodeId}`,
          speaker: opts.speakerName ?? null,
          source: opts.source ?? null,
        };
        liveAnnouncement = i18n.fmt(rt.targetNodeHighlighted, { node: nodeId });
      },
    });
  }

  const scrollToSubtitle = (domId: string, source: HighlightSource = "hash") =>
    scrollToTarget(() => document.getElementById(domId), {
      focus: true,
      onFound: () => (highlight = { kind: "subtitle", domId, source }),
    });
  const scrollToAnchorId = (id: string) =>
    scrollToTarget(() => document.getElementById(id), {
      block: "start",
      focus: true,
      unfilter: "if-missing",
      waitTick: true,
    });
  const scrollToSubquest = (id: number) => {
    const tid = flattened?.subquestIdToAnchorId.get(id);
    return tid === undefined ? Promise.resolve(false) : scrollToAnchorId(`subquest-${tid}`);
  };
  const jumpToChange = (t: ChangeJumpTarget) =>
    t.kind === "line"
      ? scrollToLine(t.convKey, t.nodeId, { source: "change" })
      : scrollToSubtitle(t.domId, "change");
  const jumpToSpeakerHit = (item: FlatScriptLine, fallback?: string | null) =>
    scrollToLine(item.convKey, item.nodeId, {
      source: "speaker",
      speakerName: item.line.speaker_name ?? fallback ?? null,
    });
  const jumpToCueHit = (item: script.FlatRedactedLine, explicitKey?: string) =>
    scrollToRedactedLine(item, {
      source: "speaker",
      cueKey: explicitKey ?? item.cueKeys.find((k) => cueStepper.has(k)) ?? item.primaryCueKey,
    });

  async function applyHashTarget(): Promise<boolean> {
    if (destroyed || typeof window === "undefined") return false;
    const raw = window.location.hash.replace(/^#/, "");
    const intAfter = (pfx: string) =>
      raw.startsWith(pfx) ? Number.parseInt(raw.slice(pfx.length), 10) : Number.NaN;
    if (raw === "unattached-conversations") return scrollToAnchorId(raw);
    if (raw.startsWith("subtitle-")) return (await scrollToSubtitle(raw, "hash"), true);
    const sq = intAfter("subquest-");
    if (!Number.isNaN(sq)) return scrollToSubquest(sq);
    const nd = intAfter("node-");
    if (!Number.isNaN(nd)) {
      const targetConv =
        p.pool_window && nd === p.pool_window.target_dialog_node_id
          ? p.pool_window.target_conversation_key
          : dlgUrl.resolveFullConvKey(cid, q.conv);
      await scrollToLine(targetConv, nd, { focus: true, source: "hash" });
      return true;
    }
    return false;
  }

  const runInitialLanding: Attachment<HTMLElement> = (node) => {
    scriptContainer = node;
    const key = `${ch}:${cid}:${activeView}:${q.changes}:${q.speaker ?? ""}:${q.conv ?? ""}:${q.node ?? ""}:${q.cue ?? ""}`;
    if (key !== lastLandedKey) {
      lastLandedKey = key;
      void tick().then(async () => {
        if (destroyed || typeof window === "undefined" || (await applyHashTarget())) return;
        const pw = p.pool_window;
        if (pw) {
          await scrollToLine(pw.target_conversation_key, pw.target_dialog_node_id, {
            focus: true,
            source: "hash",
          });
        } else if (q.changes && q.speaker && visibleSpeakerMatches.length) {
          const hit = resolveSpeakerChangeLandingTarget(
            visibleSpeakerMatches,
            visibleChangeTargets,
          );
          if (!hit) return;
          speakerStepper.setIndex(hit.matchIdx);
          if (hit.changeIdx !== null) changeStepper.setIndex(hit.changeIdx);
          await jumpToSpeakerHit(hit.match, q.speaker);
        } else if (q.changes && visibleChangeTargets.length) {
          changeStepper.setIndex(0);
          await jumpToChange(visibleChangeTargets[0]!);
        } else if (q.speaker && visibleSpeakerMatches.length) {
          speakerStepper.setIndex(0);
          await jumpToSpeakerHit(visibleSpeakerMatches[0]!, q.speaker);
        } else if (hasVoiceCues && q.cue && redView.cueMatches.length) {
          cueStepper.setIndex(0);
          await jumpToCueHit(redView.cueMatches[0]!);
        }
      });
    }
    return () => {
      if (scriptContainer === node) scriptContainer = null;
    };
  };

  async function toggleSpotlight(
    kind: "speaker" | "cue",
    key: string,
    origin: SpeakerToggleOrigin,
    anchor?: SpeakerMatchAnchor | string | null,
  ): Promise<void> {
    const opId = ++speakerToggleOpId;
    const stepper = kind === "speaker" ? speakerStepper : cueStepper;
    const tr = resolveSpeakerToggleTransition(stepper.selected, key, origin);
    stepper.setSelected([...tr.nextSpeakers]);
    if (tr.removedSpeaker !== null) {
      if (!stepper.active) filterMatchingConvs = false;
      const cur =
        highlight?.kind === "line"
          ? highlight.speaker
          : highlight?.kind === "redacted"
            ? highlight.cueKey
            : null;
      if (highlight?.source === "speaker" && (!stepper.active || cur === tr.removedSpeaker))
        clearHighlight("speaker");
      return;
    }
    if (tr.shouldSyncMatchToAnchor) {
      const idx =
        kind === "speaker"
          ? resolveSpeakerMatchIndex(
              visibleSpeakerMatches,
              typeof anchor === "object" ? anchor : null,
            )
          : typeof anchor === "string"
            ? Math.max(
                0,
                redView.cueMatches.findIndex((i) => i.domKey === anchor),
              )
            : 0;
      stepper.setIndex(idx);
      return;
    }
    if (tr.shouldCloseMobileDrawer) {
      stepper.setHovered(null);
      mobilePanelOpen = false;
    }
    if (!tr.shouldAutoScroll) return;
    await tick();
    if (destroyed || opId !== speakerToggleOpId || !stepper.has(key)) return;
    if (kind === "speaker" && visibleSpeakerMatches[0])
      await jumpToSpeakerHit(visibleSpeakerMatches[0], key);
    else if (kind === "cue" && redView.cueMatches[0])
      await jumpToCueHit(redView.cueMatches[0], key);
  }

  function stepSpotlight(kind: "speaker" | "cue" | "change", delta: -1 | 1): void {
    if (kind === "speaker") {
      const n = speakerStepper.step(delta, visibleSpeakerMatches.length);
      if (n !== null) void jumpToSpeakerHit(visibleSpeakerMatches[n]!);
    } else if (kind === "cue") {
      const n = cueStepper.step(delta, redView.cueMatches.length);
      if (n !== null) void jumpToCueHit(redView.cueMatches[n]!);
    } else {
      const n = changeStepper.step(delta, visibleChangeTargets.length);
      if (n !== null) void jumpToChange(visibleChangeTargets[n]!);
    }
  }

  function handleCopyPermalink(convKey: string, nodeId: number): void {
    const dupes = flattened?.duplicateNodeIds ?? new Set<number>();
    const hash = `node-${nodeId}`;
    const rel =
      !d.is_bounded && (col.kind === "talk_type" || poolDuplicateNodeIds.has(nodeId))
        ? dlgUrl.buildDialogueConversationUrl(convKey, {
            channel: ch,
            locale: loc,
            secondaryLocale: secLoc,
            hash,
          })
        : colUrl({
            changes: q.changes,
            conv: d.is_bounded && dupes.has(nodeId) ? convKey : null,
            node: !d.is_bounded ? nodeId : null,
            hash,
          });
    copyAbs(`link:${convKey}:${nodeId}`, rel);
  }

  const pickKey = (st: SpotlightStepper<string>, urlKey: string | null) =>
    !st.active
      ? null
      : st.selected.length === 1
        ? st.selected[0]!
        : urlKey && st.has(urlKey)
          ? urlKey
          : null;

  function navigateCollection(
    over: Partial<{
      locale: searchUrl.Locale;
      secondaryLocale: searchUrl.Locale | null;
      view: dlgUrl.DialogueCollectionView;
      changes: boolean;
      node: number | null;
      page: number;
    }>,
  ): void {
    if (over.changes === false) clearHighlight("change");
    const locale = over.locale ?? loc;
    const secondaryLocale =
      over.secondaryLocale !== undefined
        ? over.secondaryLocale
        : secLoc === locale
          ? locale === "CHS"
            ? "EN"
            : "CHS"
          : secLoc;
    const view = over.view ?? activeView;
    const viewChanged = view !== activeView;
    const changes = view === "redacted" ? false : (over.changes ?? q.changes);
    const node = view === "redacted" ? null : over.node !== undefined ? over.node : q.node;
    const keepPos = !viewChanged && over.node === undefined && over.page === undefined;
    const speaker = locale !== loc ? null : pickKey(speakerStepper, q.speaker);
    const cueKey = pickKey(cueStepper, script.resolveVoiceCueParam(voiceCues, q.cue ?? null));
    const cue = hasVoiceCues && cueKey ? (cueLabelByKey.get(cueKey) ?? q.cue ?? null) : null;
    const conv = keepPos ? q.conv : null;
    const preserveScroll = keepPos && over.changes === undefined;
    const page = viewChanged ? (over.page ?? 1) : (over.page ?? q.page);
    const hash =
      keepPos && typeof window !== "undefined" && window.location.hash.length > 1
        ? window.location.hash
        : null;
    if (preserveScroll)
      lastLandedKey = `${ch}:${cid}:${view}:${changes}:${speaker ?? ""}:${conv ?? ""}:${node ?? ""}:${cue ?? ""}`;
    router.get(
      colUrl({
        locale,
        secondaryLocale,
        view,
        changes,
        speaker,
        cue,
        conv,
        node,
        radius: q.radius,
        page,
        limit: q.limit,
        hash,
      }),
      {},
      { preserveState: keepPos, preserveScroll },
    );
  }

  function switchChannel(channel: searchUrl.Channel): void {
    if (channel === ch) return;
    const view: dlgUrl.DialogueCollectionView = channel === "BETA" ? activeView : "conversations";
    router.get(
      colUrl({
        channel,
        view,
        changes: view === "conversations" && q.changes && Boolean(d.other_channel_has_changelog),
        speaker: q.speaker,
        conv: q.conv,
        node: view === "redacted" ? null : q.node,
        radius: q.radius,
        page: (!d.is_bounded && q.changes) || view !== activeView ? 1 : q.page,
        limit: q.limit,
      }),
    );
  }

  function handlePoolJumpSubmit(event: SubmitEvent): void {
    event.preventDefault();
    const cleaned = poolJumpInput.trim();
    if (!cleaned) {
      poolJumpError = null;
      navigateCollection({ node: null, page: 1 });
      return;
    }
    const node = /^\d+$/.test(cleaned) ? Number.parseInt(cleaned, 10) : Number.NaN;
    if (!Number.isSafeInteger(node) || node < 0) {
      poolJumpError = rt.poolJumpInvalid;
      return;
    }
    poolJumpError = null;
    router.get(colUrl({ changes: q.changes, node, radius: q.radius, hash: `node-${node}` }));
  }

  const toggleFromPanel = (kind: "speaker" | "cue") => (key: string, fromDrawer: boolean) =>
    void toggleSpotlight(kind, key, fromDrawer ? "cast-drawer" : "cast-sidebar");
  const enterChangesMode = () =>
    navigateCollection(
      d.is_bounded
        ? { changes: true }
        : { view: "conversations", changes: true, node: null, page: 1 },
    );
  const handleMinimapScrub = (item: script.MinimapLineEntry, opts?: { dragging?: boolean }) =>
    "line" in item
      ? void scrollToLine(item.convKey, item.nodeId, { highlight: false })
      : void scrollToRedactedLine(item, {
          highlight: false,
          autoOpen: !(opts?.dragging ?? false),
        });
  const navSparklines = $derived(
    flattened
      ? script.buildSpeakerSparklines(flattened.lines.length, flattened.speakerLineIndices)
      : new Map<string, readonly number[]>(),
  );
  const cueSparklines = $derived(
    flattenedRedacted
      ? script.buildSpeakerSparklines(
          flattenedRedacted.lines.length,
          flattenedRedacted.cueLineIndices,
        )
      : new Map<string, readonly number[]>(),
  );
</script>

{#snippet filterCheck(checked: boolean, label: string, onChange: (v: boolean) => void)}
  <label class="inline-flex cursor-pointer items-center gap-1.5 select-none">
    <input
      type="checkbox"
      {checked}
      onchange={(e) => onChange(e.currentTarget.checked)}
      class="size-3.5 rounded border-input accent-primary"
    />
    <span>{label}</span>
  </label>
{/snippet}

{#snippet noChangesBanner()}
  <div
    class="flex flex-col gap-2.5 rounded-xl border border-border-subtle bg-surface-subtle px-4 py-3 text-xs text-muted-foreground"
  >
    <div class="flex flex-col gap-1">
      <p class="font-medium text-foreground">{i18n.fmt(rt.noChangesInLocale, { locale: loc })}</p>
      {#if counterpartSummary && d.counterpart_locale}
        <p>
          {i18n.fmt(rt.noChangesCounterpartNotice, {
            locale: d.counterpart_locale,
            summary: counterpartSummary,
          })}
        </p>
      {/if}
    </div>
    {#if counterpartSummary && d.counterpart_locale}
      {const targetLoc = $derived(d.counterpart_locale)}
      {const pOpt = $derived(d.is_bounded ? {} : { page: 1 })}
      <div class="flex flex-wrap items-center gap-2">
        <Button
          size="xs"
          variant="default"
          onclick={() => navigateCollection({ locale: targetLoc, ...pOpt })}
        >
          {i18n.fmt(rt.switchToCounterpartLocale, { locale: targetLoc })}
        </Button>
        {#if secLoc === null}
          <Button
            size="xs"
            variant="outline"
            onclick={() => navigateCollection({ secondaryLocale: targetLoc, ...pOpt })}
          >
            {rt.enableBilingualView}
          </Button>
        {/if}
      </div>
    {/if}
  </div>
{/snippet}

{#snippet stepControls(
  idx: number,
  total: number,
  onStep: (d: -1 | 1) => void,
  prevLabel: string,
  nextLabel: string,
  compact = false,
)}
  {const sides = $derived([
    [-1, prevLabel],
    [1, nextLabel],
  ] as const)}
  <div class="inline-flex items-center gap-1">
    {#each sides as [dl, lbl] (dl)}
      {#if dl === 1}
        <span class="min-w-12 text-center font-mono text-[11px] text-muted-foreground">
          {total > 0 ? i18n.fmt(rt.stepCounter, { current: idx + 1, total }) : "0 / 0"}
        </span>
      {/if}
      <Button
        variant="outline"
        size="xs"
        disabled={!total}
        onclick={() => onStep(dl)}
        aria-label={lbl}
        title={compact ? lbl : undefined}
      >
        {#if dl === -1}<ChevronLeft class="size-3.5" aria-hidden="true" />{/if}
        <span class={compact ? "hidden sm:inline" : undefined}>{lbl}</span>
        {#if dl === 1}<ChevronRight class="size-3.5" aria-hidden="true" />{/if}
      </Button>
    {/each}
  </div>
{/snippet}

{#snippet spotlightBar(kind: "speaker" | "cue")}
  {const isSp = $derived(kind === "speaker")}
  {const st = $derived(isSp ? speakerStepper : cueStepper)}
  {const colors = $derived(isSp ? speakerColors : voiceCueColors)}
  {const total = $derived(isSp ? visibleSpeakerMatches.length : redView.cueMatches.length)}
  <div class={cn(STICKY_BAR, "border-primary/30 py-2")}>
    <div class="flex flex-wrap items-center gap-1.5">
      {#each st.selected as key (key)}
        {const label = $derived(isSp ? key : (cueLabelByKey.get(key) ?? key))}
        <button
          type="button"
          aria-label={i18n.fmt(i18n.t.search.filters.chipRemove, { label })}
          onclick={() => void toggleSpotlight(kind, key, "chip")}
          class={cn(
            "inline-flex items-center gap-1.5 rounded-full border border-border bg-surface-subtle px-2.5 py-0.5 font-medium text-foreground transition-colors hover:border-primary/50",
            !isSp && "font-mono",
          )}
        >
          <span
            class="size-2 rounded-full bg-[var(--dot-color)]"
            style:--dot-color={colors.get(key) ?? "var(--primary)"}
            aria-hidden="true"
          ></span>
          <svelte:element this={isSp ? "span" : "code"} lang={isSp ? primaryLang : "en"}>
            {label}
          </svelte:element>
          <X class="size-3 text-muted-foreground" aria-hidden="true" />
        </button>
      {/each}
      {#if isSp && st.selected.length === 1}
        <AppLink
          href={searchHref({ secondary_locale: secLoc, speaker_name: st.selected[0]! })}
          title={rt.speakerMenu.searchAllText}
          aria-label={rt.speakerMenu.searchAllText}
          class="inline-flex h-6 items-center gap-1 rounded-md border border-border-subtle bg-surface-subtle px-2 text-[11px] font-medium text-muted-foreground transition-colors hover:border-primary/40 hover:text-primary"
        >
          <Search class="size-3" aria-hidden="true" />
          <span class="hidden sm:inline">{rt.speakerMenu.searchAllText}</span>
        </AppLink>
      {/if}
    </div>
    <div class="flex flex-wrap items-center gap-2">
      {@render stepControls(
        st.safeIndex(total),
        total,
        (dl) => stepSpotlight(kind, dl),
        rt.prevMatch,
        rt.nextMatch,
      )}
      {#if isSp || isRedactedVoiceMode}
        {@render filterCheck(
          filterMatchingConvs,
          rt.filterMatchingConvs,
          (v) => (filterMatchingConvs = v),
        )}
      {/if}
    </div>
  </div>
{/snippet}

{#snippet changesBar(isPool: boolean)}
  <div
    class={cn(
      STICKY_BAR,
      "border-diff-mod-border py-2.5",
      isPool && "sticky top-0 z-20 lg:top-[var(--sticky-header-offset)]",
    )}
  >
    <div class="flex flex-wrap items-center gap-2">
      <span class="inline-flex items-center gap-1.5 font-semibold text-foreground">
        <FileDiff class="size-4 text-diff-mod-foreground" aria-hidden="true" />
        <span>{rt.changesBarTitle}</span>
      </span>
      {#each changeBadgesFor(isPool) as badge, idx (idx)}
        <StatusBadge tone={badge.tone} class="py-0.5">{badge.text}</StatusBadge>
      {/each}
      {#if isPool && p.pool_page?.changes_only}
        <span class="font-mono text-[11px] text-muted-foreground tabular-nums">
          {i18n.count(rt.poolChangedConvsCount, p.pool_page.total_conversations)}
        </span>
      {/if}
    </div>
    <div class="flex flex-wrap items-center gap-2">
      {#if !isPool}
        {@render stepControls(
          changeStepper.safeIndex(visibleChangeTargets.length),
          visibleChangeTargets.length,
          (dl) => stepSpotlight("change", dl),
          rt.changesPrev,
          rt.changesNext,
          true,
        )}
        {@render filterCheck(
          filterChangedConvs,
          rt.changesFilterConvs,
          (v) => (filterChangedConvs = v),
        )}
      {/if}
      <DiffViewToggle value={diffDisplayMode} onchange={(next) => (diffDisplayMode = next)} />
      <Button
        variant="outline"
        size="xs"
        onclick={() =>
          navigateCollection(isPool ? { changes: false, page: 1 } : { changes: false })}
      >
        <X class="size-3" aria-hidden="true" />
        <span>{rt.exitChangesMode}</span>
      </Button>
    </div>
  </div>
{/snippet}

{#snippet subquestHeader(step: script.CoalescedSubquestStep, idx: number, muted: boolean)}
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
      lang={primaryLang}
      class={cn(
        "text-sm",
        muted ? "font-medium text-muted-foreground" : "font-semibold text-foreground",
      )}
    >
      {step.label}
    </h2>
    {#if secLoc && step.secondaryLabel}
      <span
        lang={secondaryLang}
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
        "max-w-full min-w-0 font-mono text-[11px] break-words",
        muted
          ? "text-muted-foreground/75"
          : step.subquestIds.length === 1
            ? "text-muted-foreground"
            : "text-muted-foreground/80",
      )}
    >
      {#each step.subquestIds as id, i (id)}{i === 0 ? "subquest:" : ", "}<span
          class={step.subquestIds.length > 1 && step.hasContent && id === step.subquestId
            ? "font-semibold text-foreground"
            : undefined}
        >
          {id}
        </span>{/each}
    </code>
  {/if}
{/snippet}

{#snippet subText(
  text: string,
  change: { readonly kind?: string; readonly diff?: readonly DiffBlock[] } | null | undefined,
  lang: string,
)}
  {#if q.changes && diffDisplayMode === "diff" && change?.kind === "modified" && (change.diff?.length ?? 0) > 0}
    <DiffView blocks={change.diff ?? []} {text} {lang} />
  {:else}{text}{/if}
{/snippet}

{#snippet renderSubtitleBlock(sub: SubtitleView)}
  {const domId = $derived(`subtitle-${sub.cutscene_id}-${sub.text_key}`)}
  {const subKind = $derived(script.resolveSubtitleChangeKind(sub))}
  {const isTarget = $derived(effHl.subtitleId === domId)}
  <article
    id={domId}
    tabindex="-1"
    class={cn(
      "flex scroll-mt-[calc(var(--sticky-header-offset)+4.5rem)] flex-col gap-2 rounded-xl border bg-surface-subtle/80 p-3.5 transition-colors outline-none",
      q.changes && subKind === "modified"
        ? "border-diff-mod-border bg-diff-mod/25"
        : q.changes && subKind === "added"
          ? "border-diff-add-border bg-diff-add/25"
          : isTarget
            ? "border-primary bg-accent/45"
            : "border-border-subtle",
      isTarget && "border-primary ring-2 ring-primary/60",
    )}
  >
    <header class="flex flex-wrap items-center justify-between gap-2">
      <div class="flex flex-wrap items-center gap-1.5">
        <Film class="size-3.5 text-primary" aria-hidden="true" />
        <span class="text-xs font-semibold text-foreground">{rt.cutsceneSubtitleBadge}</span>
        {#if showTechIds}
          <code lang="en" class="font-mono text-[11px] text-muted-foreground">
            cutscene:{sub.cutscene_id} · {sub.text_key}
          </code>
        {/if}
        {#if q.changes && (subKind === "added" || subKind === "modified")}
          <StatusBadge tone={subKind === "added" ? "add" : "mod"} size="xs">
            {subKind === "added"
              ? i18n.t.search.results.changeAdded
              : i18n.t.search.results.changeModified}
          </StatusBadge>
        {/if}
      </div>
      <DialogueLineActions
        copiedId={clipboard.copiedId}
        copyLineId={`sub:${domId}`}
        copyLinkId={`sublink:${domId}`}
        onCopyLine={() => void clipboard.copy(`sub:${domId}`, sub.text ?? "")}
        onCopyPermalink={() =>
          copyAbs(`sublink:${domId}`, colUrl({ changes: q.changes, hash: domId }))}
        onOpenHistory={() =>
          (historyTarget = {
            textKey: sub.text_key,
            textSource: "Subtitle",
            locale: loc,
            secondaryLocale: secLoc,
            channel: ch,
          })}
      />
    </header>
    <div class={cn(secLoc !== null && "grid gap-3 md:grid-cols-2 md:gap-0")}>
      <div lang={primaryLang} class={cn(SUB_BODY, secLoc && "md:pr-4")}>
        {@render subText(sub.text ?? "", sub.change, primaryLang)}
      </div>
      {#if secLoc !== null}
        <div
          lang={secondaryLang}
          class={cn(
            SUB_BODY,
            "border-t border-border-subtle pt-2 md:border-t-0 md:border-l md:pt-0 md:pl-4",
          )}
        >
          {#if sub.secondary?.text}
            {@render subText(sub.secondary.text, sub.secondary.change, secondaryLang)}
          {:else}
            <span class="text-xs text-muted-foreground italic">
              {i18n.fmt(i18n.t.search.results.noSecondary, { locale: secLoc })}
            </span>
          {/if}
        </div>
      {/if}
    </div>
  </article>
{/snippet}

{#snippet playscript(conversation: ConversationView, isPool = false)}
  <PlayscriptConversation
    channel={ch}
    {conversation}
    locale={loc}
    secondaryLocale={secLoc}
    {showTechIds}
    changesMode={q.changes}
    {diffDisplayMode}
    showConversationHeader={isPool}
    selectedSpeakers={isPool ? undefined : speakerStepper.selectedSet}
    speakerColors={isPool ? undefined : speakerColors}
    highlightedLineKey={effHl.lineKey}
    duplicateNodeIds={isPool ? poolDuplicateNodeIds : (flattened?.duplicateNodeIds ?? new Set())}
    onOpenHistory={(target) => (historyTarget = target)}
    onOpenSpeakerMenu={(trigger, target) => speakerPopover?.open(trigger, target)}
    {voiceMenu}
    {...voiceProps}
    onJumpToNode={(k, nodeId) => void scrollToLine(k, nodeId, { focus: true, source: "jump" })}
    onCopyPermalink={handleCopyPermalink}
    onCopyLine={(id, text) => void clipboard.copy(id, text)}
    copiedId={clipboard.copiedId}
  />
{/snippet}

{#snippet redactedSection(talks: readonly RedactedTalkView[], heading?: string, bounded = true)}
  <RedactedTalksSection
    {talks}
    locale={loc}
    secondaryLocale={secLoc}
    {showTechIds}
    copiedId={clipboard.copiedId}
    {heading}
    framed={bounded}
    openTalkIds={bounded ? openRedactedSet : undefined}
    onToggleTalk={bounded ? handleRedactedToggle : undefined}
    hideHeaderExpandButton={bounded}
    selectedVoiceCues={bounded && hasVoiceCues ? cueStepper.selectedSet : undefined}
    voiceCueColors={bounded && hasVoiceCues ? voiceCueColors : undefined}
    highlightedRedactedKey={bounded ? effHl.redactedKey : undefined}
    onToggleVoiceCue={bounded && hasVoiceCues
      ? (cueKey, domKey) => void toggleSpotlight("cue", cueKey, "inline-popover", domKey)
      : undefined}
    {...voiceProps}
    onCopyText={(id, value) => void clipboard.copy(id, value)}
  />
{/snippet}

<svelte:window onhashchange={() => void applyHashTarget()} />
<svelte:head><title>{displayTitle} — {dt.pageTitle} — {i18n.t.siteName}</title></svelte:head>

<AppShell
  bundle={p.bundle}
  channel={ch}
  locale={loc}
  activeNav="dialogue"
  requiresDialogue
  onChannelSwitch={switchChannel}
>
  <span class="sr-only" role="status" aria-live="polite">{liveAnnouncement}</span>

  <div
    class={cn(
      "flex flex-col gap-5",
      d.is_bounded && activeMinimapLines.length > 0 && "lg:pr-8 2xl:pr-0",
    )}
  >
    <header class="flex flex-col gap-3 border-b border-border pb-4">
      <BreadcrumbNav items={breadcrumbs} />
      <div class="flex flex-wrap items-start justify-between gap-3">
        <div class="flex min-w-0 flex-col gap-1.5">
          <div class="flex flex-wrap items-center gap-1.5">
            <Badge
              variant="secondary"
              class={col.quest_family ? "font-mono" : undefined}
              lang={col.quest_family ? "en" : undefined}
            >
              {col.quest_family || dlgUrl.getCollectionKindLabel(col.kind, i18n.t)}
            </Badge>
            <code lang="en" class="font-mono text-xs text-muted-foreground">{cid}</code>
            {#if col.quest_tag}
              <AppLink
                href={dlgUrl.buildDialogueTagUrl(col.quest_tag, loc, ch)}
                class="archival-pill"
              >
                <Tag class="size-3" aria-hidden="true" />
                <span>{dlgUrl.getQuestTagLabel(col.quest_tag, i18n.t)}</span>
                <span lang="en" class="font-mono text-[10px] opacity-75">{col.quest_tag}</span>
              </AppLink>
            {/if}
            {#if d.series_ref}
              <AppLink
                href={dlgUrl.buildDialogueSeriesUrl(d.series_ref.series_id, loc, ch)}
                class="archival-pill"
              >
                <Layers class="size-3 shrink-0" aria-hidden="true" />
                <span lang="en" class="font-mono text-[10px]">series:{d.series_ref.series_id}</span>
                {#if d.series_ref.title}
                  <span lang={primaryLang} class="max-w-44 truncate">{d.series_ref.title}</span>
                {/if}
              </AppLink>
            {/if}
            {#if d.is_new_in_changelog && chVer}
              <StatusBadge tone="add" class="py-0.5">
                {i18n.fmt(rt.newInPatchBadge, { version: chVer })}
              </StatusBadge>
            {/if}
          </div>

          <h1
            lang={d.is_bounded ? primaryLang : undefined}
            class="text-xl font-semibold tracking-tight"
          >
            {displayTitle}
          </h1>
          {#if secLoc && d.is_bounded && d.secondary_title}
            <p lang={secondaryLang} class="text-sm font-medium text-muted-foreground">
              {d.secondary_title}
            </p>
          {/if}
          {#if d.is_bounded}
            {#if col.desc}
              <p lang={primaryLang} class="max-w-3xl text-xs leading-relaxed text-muted-foreground">
                {col.desc}
              </p>
            {/if}
            {#if secLoc && d.secondary_desc}
              <p
                lang={secondaryLang}
                class="max-w-3xl text-xs leading-relaxed text-muted-foreground/85"
              >
                {d.secondary_desc}
              </p>
            {/if}
          {:else if poolDesc}
            <p lang="en" class="max-w-3xl font-mono text-xs text-muted-foreground">{poolDesc}</p>
          {/if}

          <div class="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
            <span>
              {i18n.count(bt.conversationsCount, col.conversation_count ?? 0)} · {i18n.count(
                bt.linesCount,
                col.line_count ?? 0,
              )}
            </span>
            {#if d.is_bounded && (d.voiced_line_count ?? 0) > 0}
              <span aria-hidden="true">·</span>
              <VoicedCount count={d.voiced_line_count ?? 0} title={dt.voice.voicedBadgeTooltip} />
            {/if}
            {#if (d.subtitle_count ?? 0) > 0}
              <span aria-hidden="true">·</span>
              <span>{i18n.count(bt.subtitlesCount, d.subtitle_count ?? 0)}</span>
            {/if}
            {#if redactedLines > 0}
              <StatusBadge tone="warn">
                <EyeOff class="size-3 shrink-0" aria-hidden="true" />
                <span>{i18n.count(rt.redactedBadge, redactedLines)}</span>
              </StatusBadge>
              {#if (d.redacted_voiced_line_count ?? 0) > 0}
                <StatusBadge
                  tone="neutral"
                  mono
                  title={dt.voice.voicedBadgeTooltip}
                  class="text-foreground"
                >
                  <Volume2 class="size-3 shrink-0 text-primary" aria-hidden="true" />
                  <span>
                    {i18n.count(rdt.voicedSummaryBadge, d.redacted_voiced_line_count ?? 0)}
                  </span>
                </StatusBadge>
              {/if}
            {/if}
            {#if questContent && flattened?.unattachedSummary}
              <span aria-hidden="true">·</span>
              <button
                type="button"
                onclick={() => void scrollToAnchorId("unattached-conversations")}
                class="inline-flex items-center gap-1 rounded-full border border-primary/35 bg-accent/45 px-2 py-px text-[11px] font-medium text-accent-foreground transition-colors hover:border-primary/60 hover:bg-accent"
              >
                <span>
                  {flattened.unattachedSummary.convCount > 0
                    ? i18n.count(rt.unattachedJumpLink, flattened.unattachedSummary.convCount)
                    : rt.unattachedConversations}
                </span>
                <ArrowDown class="size-3 shrink-0" aria-hidden="true" />
              </button>
            {/if}
          </div>
        </div>

        <div class="flex flex-wrap items-center gap-2">
          <LocaleSwitcher
            locales={p.supported_locales}
            value={loc}
            onSelect={(l) => navigateCollection({ locale: l, ...pageReset })}
          />
          <SecondaryLocaleToggle
            counterpartLocale={counterpart}
            active={secLoc !== null}
            onclick={() =>
              navigateCollection({
                secondaryLocale: secLoc === null ? counterpart : null,
                ...pageReset,
              })}
          />
          <button
            type="button"
            aria-pressed={showTechIds}
            onclick={() => (showTechIds = !showTechIds)}
            class={cn(
              TOOLBAR_BTN,
              showTechIds
                ? "border-primary/50 bg-accent text-accent-foreground"
                : "text-muted-foreground hover:text-foreground",
            )}
          >
            <Hash class="size-3.5" aria-hidden="true" />
            <span>{rt.showTechIds}</span>
          </button>
          {#if dlgUrl.hasCollectionChangelogUpdates(d, secLoc !== null) && (!q.changes || activeView === "redacted")}
            <button
              type="button"
              onclick={enterChangesMode}
              class="inline-flex h-8 items-center gap-1.5 rounded-lg border border-diff-mod-border bg-diff-mod px-2.5 text-xs font-medium text-diff-mod-foreground transition-colors hover:opacity-90"
            >
              <FileDiff class="size-3.5" aria-hidden="true" />
              <span>{viewChangesSummary}</span>
            </button>
          {/if}
          {#if (col.line_count ?? 0) > 0 || (d.subtitle_count ?? 0) > 0}
            <AppLink
              href={searchHref({ collection_id: cid })}
              class={cn(TOOLBAR_BTN, "hover:bg-surface-subtle hover:text-foreground")}
            >
              <Search class="size-3.5" aria-hidden="true" />
              <span>{rt.searchInCollection}</span>
            </AppLink>
          {/if}
          {#if d.is_bounded ? hasBoundedNav : (d.speaker_count ?? 0) > 0}
            {#each [true, false] as isDesktop (isDesktop)}
              <button
                type="button"
                aria-expanded={isDesktop ? desktopPanelOpen : mobilePanelOpen}
                onclick={() =>
                  isDesktop ? (desktopPanelOpen = !desktopPanelOpen) : (mobilePanelOpen = true)}
                class={cn(
                  TOOLBAR_BTN,
                  "hover:text-foreground",
                  isDesktop ? "hidden xl:inline-flex" : "inline-flex xl:hidden",
                )}
              >
                <PanelRightOpen class="size-3.5" aria-hidden="true" />
                <span>{navPanelLabel}</span>
              </button>
            {/each}
          {/if}
        </div>
      </div>

      {#if (d.activities?.length ?? 0) > 0 || adjacentNav}
        <div class="flex flex-wrap items-center justify-between gap-2 pt-1 text-xs">
          <div class="flex flex-wrap items-center gap-2">
            {#each d.activities ?? [] as act (act.activity_id)}
              <AppLink
                href={dlgUrl.buildDialogueActivityUrl(act.activity_id, loc, ch)}
                class="archival-pill border-border px-2.5 py-0.5 text-xs text-foreground"
              >
                <Calendar class="size-3" aria-hidden="true" />
                <span lang={act.title ? primaryLang : undefined}>
                  {act.title || i18n.fmt(bt.untitledActivity, { id: act.activity_id })}
                </span>
              </AppLink>
            {/each}
          </div>
          {#if adjacentNav}
            <div class="flex items-center gap-2">
              {#if adjacentNav.prevId}
                <AppLink
                  href={colUrl({}, `quest:${adjacentNav.prevId}`)}
                  class="archival-action h-auto px-2 py-1"
                >
                  <ArrowLeft class="size-3" aria-hidden="true" />
                  <span>{adjacentNav.prevLabel}</span>
                </AppLink>
              {/if}
              {#if adjacentNav.seriesId !== null && adjacentNav.counter}
                <AppLink
                  href={dlgUrl.buildDialogueSeriesUrl(adjacentNav.seriesId, loc, ch)}
                  class="font-mono text-[11px] text-muted-foreground tabular-nums hover:text-primary hover:underline"
                >
                  {adjacentNav.counter}
                </AppLink>
              {/if}
              {#if adjacentNav.nextId}
                <AppLink
                  href={colUrl({}, `quest:${adjacentNav.nextId}`)}
                  class="archival-action h-auto px-2 py-1"
                >
                  <span>{adjacentNav.nextLabel}</span>
                  <ArrowRight class="size-3" aria-hidden="true" />
                </AppLink>
              {/if}
            </div>
          {/if}
        </div>
      {/if}
    </header>

    {#if d.is_bounded}
      <div class="flex items-start gap-5">
        <div class="flex min-w-0 flex-1 flex-col gap-4">
          {#if q.changes || speakerStepper.active || (hasVoiceCues && cueStepper.active) || activeMinimapLines.length > 0}
            <div
              class={cn(
                "sticky top-0 z-20 flex flex-col gap-1.5 pt-1 lg:top-[var(--sticky-header-offset)]",
                !q.changes &&
                  !speakerStepper.active &&
                  !(hasVoiceCues && cueStepper.active) &&
                  "lg:contents",
              )}
            >
              {#if hasVoiceCues && cueStepper.active}{@render spotlightBar("cue")}{/if}
              {#if speakerStepper.active}{@render spotlightBar("speaker")}{/if}
              {#if q.changes}{@render changesBar(false)}{/if}
              <VerticalMinimap
                model={activeMinimapModel}
                visibleLines={activeMinimapLines}
                {scriptContainer}
                changesMode={isRedactedVoiceMode ? false : q.changes}
                targetLineIndex={targetVisibleIndex}
                stickyMobile={false}
                onScrubToLine={handleMinimapScrub}
              />
            </div>
            {#if q.changes && flattened && !flattened.changedLineIndices.length && !flattened.changedSubtitles.length}
              {@render noChangesBanner()}
            {/if}
          {/if}

          {#if redactedLines > 0}
            <div
              class="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-warning-border bg-warning/70 px-4 py-3 text-xs leading-relaxed text-warning-foreground"
            >
              <div class="flex min-w-0 flex-1 items-start gap-2.5">
                <EyeOff class="mt-0.5 size-4 shrink-0" aria-hidden="true" />
                <p class="min-w-0 flex-1">
                  {i18n.count(
                    isFullyRedacted
                      ? speakers.length > 0
                        ? rt.redactedBannerFull
                        : rt.redactedBannerFullNoCast
                      : rt.redactedBannerPartial,
                    redactedLines,
                  )}
                </p>
              </div>
              {#if redView.talks.length > 0}
                <div class="flex shrink-0 items-center gap-2">
                  <span class="font-mono text-[11px] tabular-nums opacity-85">
                    {i18n.fmt(rdt.openTalksCount, {
                      open: i18n.num(redView.openCount),
                      total: i18n.num(redView.talks.length),
                    })}
                  </span>
                  <Button
                    variant="outline"
                    size="xs"
                    aria-expanded={redView.allOpen}
                    onclick={toggleAllRedacted}
                  >
                    {redView.allOpen ? rdt.collapseAll : rdt.expandAll}
                  </Button>
                </div>
              {/if}
            </div>
          {/if}

          <div {@attach runInitialLanding} class="flex flex-col gap-4">
            {#if boundedDisplay.isEmpty}
              <EmptyState message={rt.noDialogueContent} />
            {:else if questContent}
              {#each boundedDisplay.steps as step, stepIdx (step.subquestId)}
                {const sqConvs = $derived(
                  step.conversations.filter((c) => visibleConvKeys.has(c.conversation_key)),
                )}
                {const sqSubs = $derived(step.subtitles.filter(subtitleMatchesFilters))}
                {const sqRedacted = $derived(filterVisibleRedacted(step.redactedTalks))}
                {#if !step.hasContent}
                  {#if !anyFilter}
                    <div
                      id={`subquest-${step.subquestId}`}
                      tabindex="-1"
                      class={cn(
                        "flex flex-wrap items-baseline justify-between gap-2 pb-0.5 text-muted-foreground",
                        SCROLL_ANCHOR,
                      )}
                    >
                      {@render subquestHeader(step, stepIdx, true)}
                    </div>
                  {/if}
                {:else if sqConvs.length || sqSubs.length || sqRedacted.length}
                  <section
                    id={`subquest-${step.subquestId}`}
                    tabindex="-1"
                    class={cn("flex flex-col gap-2.5", SCROLL_ANCHOR)}
                  >
                    <div class={SECTION_DIV}>{@render subquestHeader(step, stepIdx, false)}</div>
                    {#each script.interleaveSubquestContent(sqConvs, sqSubs) as item (item.key)}
                      {#if item.kind === "conversation"}{@render playscript(item.conversation)}
                      {:else}{@render renderSubtitleBlock(item.subtitle)}{/if}
                    {/each}
                    {#if sqRedacted.length > 0}{@render redactedSection(sqRedacted)}{/if}
                  </section>
                {/if}
              {/each}
              {#if boundedDisplay.unattachedConvs.length || boundedDisplay.unattachedSubs.length || boundedDisplay.unattachedRedacted.length}
                <div
                  id="unattached-conversations"
                  tabindex="-1"
                  class={cn("flex flex-col gap-4", SCROLL_ANCHOR)}
                >
                  {#if boundedDisplay.unattachedConvs.length > 0}
                    <section class="flex flex-col gap-2.5">
                      <div class={SECTION_DIV}>
                        <h2 class="text-sm font-semibold text-foreground">
                          {rt.unattachedConversations}
                        </h2>
                        <span class="font-mono text-xs text-muted-foreground tabular-nums">
                          {i18n.fmt(rt.unattachedSectionSummary, {
                            convs: i18n.num(boundedDisplay.unattachedConvs.length),
                            lines: i18n.num(boundedDisplay.unattachedLines),
                          })}
                        </span>
                      </div>
                      {#each boundedDisplay.unattachedConvs as conv (conv.conversation_key)}
                        {@render playscript(conv)}
                      {/each}
                    </section>
                  {/if}
                  {#if boundedDisplay.unattachedSubs.length > 0}
                    <section class="flex flex-col gap-2.5">
                      <h2
                        class="border-b border-border-subtle pb-1.5 text-sm font-semibold text-foreground"
                      >
                        {rt.unattachedSubtitles}
                      </h2>
                      {#each boundedDisplay.unattachedSubs as sub (`${sub.cutscene_id}:${sub.text_key}`)}
                        {@render renderSubtitleBlock(sub)}
                      {/each}
                    </section>
                  {/if}
                  {#if boundedDisplay.unattachedRedacted.length > 0}
                    {@render redactedSection(
                      boundedDisplay.unattachedRedacted,
                      rdt.unattachedRedactedHeading,
                    )}
                  {/if}
                </div>
              {/if}
            {:else if flatContent}
              {#each boundedDisplay.flatConvs as conv (conv.conversation_key)}
                {@render playscript(conv)}
              {/each}
              {#if boundedDisplay.flatRedacted.length > 0}
                {@render redactedSection(boundedDisplay.flatRedacted)}
              {/if}
            {/if}
          </div>
        </div>

        {#if hasBoundedNav}
          <BoundedNavPanel
            locale={loc}
            {speakers}
            voiceCues={isRedactedVoiceMode ? voiceCues : []}
            outline={flattened?.outline ?? []}
            unattachedSummary={flattened?.unattachedSummary ?? null}
            sparklines={navSparklines}
            {speakerColors}
            selectedSpeakers={speakerStepper.selected}
            voiceCueSparklines={cueSparklines}
            {voiceCueColors}
            selectedVoiceCues={cueStepper.selected}
            {...panelProps}
            onToggleSpeaker={toggleFromPanel("speaker")}
            onClearSpeakers={() => clearSpotlight("speaker")}
            onHoverSpeaker={(name) => speakerStepper.setHovered(name)}
            onToggleVoiceCue={isRedactedVoiceMode ? toggleFromPanel("cue") : undefined}
            onClearVoiceCues={() => clearSpotlight("cue")}
            onHoverVoiceCue={(cueKey) => cueStepper.setHovered(cueKey)}
            onJumpToSubquest={(id) => void scrollToSubquest(id)}
            onJumpToUnattached={() => void scrollToAnchorId("unattached-conversations")}
          />
        {/if}
      </div>
    {:else}
      <div class="flex flex-col gap-4">
        {#if redactedLines > 0}
          <nav
            aria-label={rdt.tabsAriaLabel}
            class="inline-flex w-fit max-w-full flex-wrap items-center gap-0.5 rounded-lg border border-border bg-surface-subtle p-0.5"
          >
            {#each poolTabs as [id, href, label, count, activeCls] (id)}
              <AppLink
                {href}
                aria-current={activeView === id ? "page" : undefined}
                class={cn(
                  "inline-flex h-7 items-center gap-1.5 rounded-md px-3 text-xs transition-colors",
                  activeView === id
                    ? activeCls
                    : "text-muted-foreground hover:bg-muted hover:text-foreground",
                )}
              >
                {#if id === "redacted"}<EyeOff class="size-3.5 shrink-0" aria-hidden="true" />{/if}
                <span>{label}</span>
                <span class="font-mono text-[11px] tabular-nums opacity-85">{count}</span>
              </AppLink>
            {/each}
          </nav>
        {/if}

        {#if activeView === "redacted"}
          {#if voiceCues.length > 0}
            {const unvoiced = $derived(
              Math.max(0, redactedLines - (d.redacted_voiced_line_count ?? 0)),
            )}
            <section
              aria-label={rdt.voiceCuesTitle}
              class="archival-card flex flex-col gap-2 px-4 py-3 text-xs"
            >
              <div class="flex flex-wrap items-center gap-1.5">
                <Volume2 class="size-3.5 shrink-0 text-primary" aria-hidden="true" />
                <h2 class="text-xs font-semibold text-foreground">{rdt.voiceCuesTitle}</h2>
                <StatusBadge tone="neutral" mono>
                  {i18n.fmt(rdt.voicedRatio, {
                    voiced: i18n.num(d.redacted_voiced_line_count ?? 0),
                    total: i18n.num(redactedLines),
                  })}
                </StatusBadge>
              </div>
              <p class="text-[11px] leading-relaxed text-muted-foreground">{rdt.voiceCuesNote}</p>
              <div class="flex flex-wrap items-center gap-1.5">
                {#each voiceCues as cue (script.voiceCueKey(cue))}
                  {const ck = $derived(script.voiceCueKey(cue))}
                  {const sel = $derived(activeVoiceCueKey === ck)}
                  <button
                    type="button"
                    aria-pressed={sel}
                    title={cue.sample_file}
                    onclick={() => (activeVoiceCueKey = sel ? null : ck)}
                    class={cn(
                      "inline-flex items-center rounded-full border px-2.5 py-0.5 font-mono text-[11px] tabular-nums transition-colors",
                      i18n.lang === "zh-Hans" ? "gap-0" : "gap-1",
                      sel
                        ? "border-primary bg-primary text-primary-foreground"
                        : "border-border bg-surface-subtle text-foreground hover:border-primary/50 hover:bg-muted",
                    )}
                  >
                    <code lang="en">{script.formatVoiceCueLabel(cue)}</code>
                    <span class={sel ? "opacity-85" : "text-muted-foreground"}>
                      {i18n.lang === "zh-Hans"
                        ? `（${i18n.num(cue.voiced_line_count)}）`
                        : `(${i18n.num(cue.voiced_line_count)})`}
                    </span>
                  </button>
                {/each}
                {#if unvoiced > 0}
                  <span
                    class="inline-flex items-center rounded-full border border-border-subtle bg-card px-2.5 py-0.5 text-[11px] text-muted-foreground tabular-nums"
                  >
                    {i18n.count(rdt.unvoicedCuePill, unvoiced)}
                  </span>
                {/if}
              </div>
              {#if activeVoiceCue}
                <div
                  class="flex flex-wrap items-center justify-between gap-2 border-t border-border-subtle pt-2 text-xs"
                >
                  <span class="font-medium text-foreground">
                    {i18n.fmt(rdt.cueFilterActive, {
                      cue: script.formatVoiceCueLabel(activeVoiceCue),
                    })}
                  </span>
                  <Button variant="outline" size="xs" onclick={() => (activeVoiceCueKey = null)}>
                    <X class="size-3" aria-hidden="true" />
                    <span>{rdt.clearCueFilter}</span>
                  </Button>
                </div>
              {/if}
            </section>
          {/if}
        {:else}
          {#if q.changes}{@render changesBar(true)}{/if}
          {#if redactedLines > 0}
            <div
              role="status"
              class="flex flex-wrap items-center justify-between gap-2.5 rounded-xl border border-warning-border bg-warning/65 px-3.5 py-2.5 text-xs text-warning-foreground"
            >
              <div class="flex min-w-0 flex-1 items-center gap-2">
                <EyeOff class="size-4 shrink-0" aria-hidden="true" />
                <p class="min-w-0 leading-relaxed">
                  {i18n.count(rt.redactedBannerPool, redactedLines)}
                </p>
              </div>
              <AppLink
                href={colUrl({ view: "redacted", limit: q.limit })}
                class="inline-flex h-7 shrink-0 items-center gap-1 rounded-md border border-warning-border bg-card/85 px-2.5 text-xs font-medium text-warning-foreground transition-colors hover:bg-card"
              >
                <span>{rdt.viewRedactedCta}</span>
                <ArrowRight class="size-3.5" aria-hidden="true" />
              </AppLink>
            </div>
          {/if}

          <div class="archival-card flex flex-wrap items-center justify-between gap-3 p-3.5">
            <form onsubmit={handlePoolJumpSubmit} class="flex flex-wrap items-center gap-2">
              <label for="pool-node-jump" class="text-xs font-medium text-muted-foreground">
                {rt.poolJumpLabel}
              </label>
              <input
                id="pool-node-jump"
                type="text"
                inputmode="numeric"
                bind:value={poolJumpInput}
                placeholder={rt.poolJumpPlaceholder}
                class="h-8 w-44 rounded-md border border-input bg-background px-2.5 font-mono text-base text-foreground outline-none placeholder:font-sans placeholder:text-xs placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/40 md:text-xs"
              />
              <Button type="submit" variant="default">{rt.poolJumpSubmit}</Button>
            </form>
            {#if p.pool_window}
              {const dirs = $derived([
                ["earlier", rt.poolWindowEarlier],
                ["later", rt.poolWindowLater],
              ] as const)}
              <div class="flex flex-wrap items-center gap-1.5">
                {#each dirs as [dir, lbl] (dir)}
                  {const href = $derived(poolStepHref(dir))}
                  <Button
                    variant="outline"
                    size="xs"
                    disabled={!href}
                    onclick={() => href && router.get(href)}
                  >
                    {#if dir === "earlier"}<ChevronLeft class="size-3.5" aria-hidden="true" />{/if}
                    <span>{lbl}</span>
                    {#if dir === "later"}<ChevronRight class="size-3.5" aria-hidden="true" />{/if}
                  </Button>
                {/each}
                <AppLink
                  href={colUrl({ changes: q.changes })}
                  class="archival-action bg-surface-subtle hover:border-border hover:text-foreground"
                >
                  {rt.poolBackToPages}
                </AppLink>
              </div>
            {/if}
          </div>

          {#if localizedPoolError !== null}<ErrorAlert message={localizedPoolError} compact />{/if}
          {#if p.pool_window}
            <div
              class="rounded-lg border border-primary/30 bg-accent/35 px-3.5 py-2 text-xs text-foreground"
            >
              {i18n.fmt(rt.poolWindowBanner, {
                node: p.pool_window.target_dialog_node_id,
                start: i18n.num(p.pool_window.start_seq_idx + 1),
                end: i18n.num(p.pool_window.end_seq_idx + 1),
                total: i18n.num(p.pool_window.total_conversations),
              })}
            </div>
          {/if}
        {/if}

        <div class="flex items-start gap-5">
          <div {@attach runInitialLanding} class="flex min-w-0 flex-1 flex-col gap-3">
            {#if poolEmpty === "no_changes"}
              {@render noChangesBanner()}
            {:else if poolEmpty && poolEmpty !== "hidden"}
              <EmptyState {...poolEmpty} />
            {:else if activeView === "redacted"}
              <section
                id="redacted-talks"
                class="flex scroll-mt-[calc(var(--sticky-header-offset)+2rem)] flex-col gap-2.5"
              >
                {@render redactedSection(
                  visiblePoolRedacted,
                  i18n.count(
                    rdt.poolRedactedHeading,
                    activeVoiceCue
                      ? visiblePoolRedacted.length
                      : (p.redacted_page?.total_talks ?? visiblePoolRedacted.length),
                  ),
                  false,
                )}
              </section>
            {:else if poolEmpty !== "hidden"}
              {#each poolConvs as conv (conv.conversation_key)}
                {@render playscript(conv, true)}
              {/each}
            {/if}

            {#if activeView === "redacted" ? p.redacted_page !== null : p.pool_page !== null}
              <PaginationBar
                page={q.page}
                total={activeView === "redacted"
                  ? p.redacted_page!.total_talks
                  : p.pool_page!.total_conversations}
                limit={q.limit}
                buildPageUrl={(page) =>
                  colUrl(
                    activeView === "redacted"
                      ? { view: "redacted", page, limit: q.limit }
                      : { changes: q.changes, page, limit: q.limit },
                  )}
              />
            {/if}
          </div>

          {#if (d.speaker_count ?? 0) > 0}
            <PoolSpeakersPanel
              channel={ch}
              collectionId={cid}
              locale={loc}
              shortSha={p.bundle.short_sha}
              totalSpeakerCount={d.speaker_count ?? 0}
              {...panelProps}
            />
          {/if}
        </div>
      </div>
    {/if}
  </div>

  <KeyHistoryDrawer
    target={historyTarget}
    versions={p.versions}
    shortSha={p.bundle.short_sha}
    onClose={() => (historyTarget = null)}
  />
  <SpeakerActionPopover
    bind:this={speakerPopover}
    isBounded={d.is_bounded}
    selectedSpeakers={speakerStepper.selectedSet}
    onToggleSpotlight={(name, target) =>
      void toggleSpotlight(
        "speaker",
        name,
        "inline-popover",
        target.convKey !== undefined && target.nodeId !== undefined
          ? { convKey: target.convKey, nodeId: target.nodeId }
          : null,
      )}
  />
  <VoiceRefsPopover
    bind:this={voicePopover}
    copiedId={clipboard.copiedId}
    onCopyPath={(id, value) => void clipboard.copy(id, value)}
    {...voiceProps}
  />
</AppShell>
