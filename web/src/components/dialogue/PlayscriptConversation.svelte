<script lang="ts">
  import ArrowUpRight from "@lucide/svelte/icons/arrow-up-right";
  import CircleCheck from "@lucide/svelte/icons/circle-check";
  import CornerDownRight from "@lucide/svelte/icons/corner-down-right";
  import Heart from "@lucide/svelte/icons/heart";
  import Moon from "@lucide/svelte/icons/moon";
  import ScrollText from "@lucide/svelte/icons/scroll-text";
  import Sun from "@lucide/svelte/icons/sun";
  import Undo2 from "@lucide/svelte/icons/undo-2";
  import User from "@lucide/svelte/icons/user";
  import Volume2 from "@lucide/svelte/icons/volume-2";
  import VolumeOff from "@lucide/svelte/icons/volume-off";

  import { DEPTH_MARGIN, localeToHtmlLang } from "@/components/dialogue/dialogue-ui.ts";
  import DialogueLineActions from "@/components/dialogue/DialogueLineActions.svelte";
  import type { SpeakerMenuTarget } from "@/components/dialogue/SpeakerActionPopover.svelte";
  import SpeakerHeader from "@/components/dialogue/SpeakerHeader.svelte";
  import VoiceRefsList, { buildVoiceLangOptions } from "@/components/dialogue/VoiceRefsList.svelte";
  import type { VoiceMenuController } from "@/components/dialogue/VoiceRefsPopover.svelte";
  import AnnotatedText from "@/components/search/AnnotatedText.svelte";
  import DiffView from "@/components/search/DiffView.svelte";
  import type { HistoryTarget } from "@/components/search/KeyHistoryDrawer.svelte";
  import { AppLink, SegmentedToggle, StatusBadge } from "@/components/shared";
  import type {
    ConditionBadgeView,
    ConversationView,
    DialogueLineView,
    VoiceConfigView,
  } from "@/generated/types";
  import { createBilingualGridAttachment } from "@/lib/bilingual-grid.ts";
  import {
    findNarratorDividerNodeIds,
    groupConversationLines,
    hasConversationMetaStrip,
    orderVoiceRefs,
    resolveLineChangeKind,
    type ExitSinkHint,
    type PlayscriptGroup,
  } from "@/lib/dialogue-script.ts";
  import { buildDialogueCollectionUrl, buildDialogueConversationUrl } from "@/lib/dialogue-url.ts";
  import { i18n } from "@/lib/i18n.svelte.ts";
  import type { Channel, Locale } from "@/lib/search-url.ts";
  import { formatDialogueSpeaker } from "@/lib/text-render.ts";
  import { cn } from "@/lib/utils.ts";
  import type { VoiceAudioController } from "@/lib/voice-audio.svelte.ts";
  import { getAvailableLanguagesForRefs, type VoiceAudioMap } from "@/lib/voice-audio.ts";

  interface Props {
    channel: Channel;
    conversation: ConversationView;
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
    voiceMenu?: VoiceMenuController;
    voiceConfig?: VoiceConfigView | null;
    voiceAudio?: VoiceAudioMap;
    voicePlayer?: VoiceAudioController;
    onJumpToNode: (convKey: string, nodeId: number) => void;
    onCopyPermalink: (convKey: string, nodeId: number) => void;
    onCopyLine: (id: string, text: string) => void;
    copiedId: string | null;
  }

  let p: Props = $props();
  const dt = $derived(i18n.t.dialogue);
  const conv = $derived(p.conversation);
  const changesMode = $derived(p.changesMode ?? false);
  const diffDisplayMode = $derived(p.diffDisplayMode ?? "diff");
  const selectedSpeakers = $derived(p.selectedSpeakers ?? new Set<string>());
  const speakerColors = $derived(p.speakerColors ?? new Map<string, string>());
  const voiceAudio = $derived(p.voiceAudio ?? {});
  const primaryLang = $derived(localeToHtmlLang(p.locale));
  const secondaryLang = $derived(p.secondaryLocale ? localeToHtmlLang(p.secondaryLocale) : "en");
  const hasSecondary = $derived(p.secondaryLocale !== null);
  const bilingualGrid = $derived(
    p.showTechIds ? "md:grid-cols-2" : "md:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_1.75rem]",
  );

  let hoveredRowIdx = $derived.by<number | null>(() => (void hasSecondary, null));
  let pinnedRowIdx = $derived.by<number | null>(() => (void hasSecondary, null));

  const isWide = (): boolean =>
    hasSecondary && typeof window !== "undefined" && window.innerWidth >= 768;
  const attachBilingualRows = createBilingualGridAttachment({
    onHover: (row) => (hoveredRowIdx = isWide() ? row : null),
    onTogglePin: (row) => {
      if (isWide()) pinnedRowIdx = pinnedRowIdx === row ? null : row;
    },
  });

  const groups = $derived(groupConversationLines(conv.lines ?? [], hasSecondary));
  const dividers = $derived(findNarratorDividerNodeIds(conv));
  const showMetaStrip = $derived(hasConversationMetaStrip(conv));
  const originText = $derived.by<string | null>(() => {
    const kind = conv.origin_kind ?? null;
    const raw = (conv.origin_label ?? "").trim();
    if (kind === "gift_set") return i18n.fmt(dt.origins.gift_set, { label: raw || "—" });
    return kind !== null ? dt.origins[kind] : raw || null;
  });
  const convHref = $derived(
    buildDialogueConversationUrl(conv.conversation_key, {
      channel: p.channel,
      locale: p.locale,
      secondaryLocale: p.secondaryLocale,
    }),
  );

  const spotColorOf = (name: string | null): string | null =>
    name === null || (selectedSpeakers.size > 0 && !selectedSpeakers.has(name))
      ? null
      : (speakerColors.get(name) ?? null);
  const hasSecSpeaker = (g: PlayscriptGroup): boolean =>
    formatDialogueSpeaker({
      speaker_name: g.secondarySpeakerName,
      override_speaker_name: g.secondaryOverrideSpeakerName,
      title_speaker_name: g.secondaryTitleSpeakerName,
    }) !== null;

  const speakerMenuHandler = (g: PlayscriptGroup) => {
    const open = p.onOpenSpeakerMenu;
    if (!open) return undefined;
    const nodeId = g.lines[0]?.dialog_node_id;
    return (trigger: HTMLElement, target: SpeakerMenuTarget) =>
      open(trigger, {
        ...target,
        convKey: conv.conversation_key,
        ...(nodeId !== undefined ? { nodeId } : {}),
      });
  };

  function resolveCond(cond: ConditionBadgeView) {
    if ((cond.kind === "quest_complete" || cond.kind === "quest_active") && cond.quest_id != null) {
      const done = cond.kind === "quest_complete";
      const title = cond.quest_title?.trim() || `quest:${cond.quest_id}`;
      return {
        icon: done ? CircleCheck : ScrollText,
        text: i18n.fmt(done ? dt.conditions.quest_complete : dt.conditions.quest_active, { title }),
        href: buildDialogueCollectionUrl(`quest:${cond.quest_id}`, {
          channel: p.channel,
          locale: p.locale,
          secondaryLocale: p.secondaryLocale,
        }),
      };
    }
    if (cond.kind === "time_day") return { icon: Sun, text: dt.conditions.time_day };
    if (cond.kind === "time_night") return { icon: Moon, text: dt.conditions.time_night };
    if (cond.kind === "fetter_level" && cond.level != null) {
      return { icon: Heart, text: i18n.fmt(dt.conditions.fetter_level, { level: cond.level }) };
    }
    if (cond.kind === "active_avatar") {
      const name = cond.label?.trim();
      return {
        icon: User,
        text: name
          ? i18n.fmt(dt.conditions.active_avatar_named, { name })
          : dt.conditions.active_avatar,
      };
    }
    return null;
  }

  function voiceBtnInfo(line: DialogueLineView, key: string) {
    const voices = orderVoiceRefs(line.voices);
    if (p.showTechIds || voices.length === 0 || !p.voiceMenu) return null;
    const audioOn = p.voiceConfig != null;
    const playable =
      audioOn && getAvailableLanguagesForRefs(p.voiceConfig, voiceAudio, voices).length > 0;
    const playing = p.voicePlayer?.isLinePlayingOrLoading(key) ?? false;
    const paused = p.voicePlayer?.isLinePaused(key) ?? false;
    const label = playing
      ? dt.voice.playingVoicePopover
      : paused
        ? dt.voice.pausedVoicePopover
        : audioOn && !playable
          ? dt.voice.audioUnavailablePopover
          : dt.voice.openVoicePopover;
    const cls = playing
      ? "border-primary/50 bg-accent text-primary shadow-xs"
      : paused
        ? "border-border bg-accent/60 text-accent-foreground"
        : audioOn
          ? playable
            ? "border-border-subtle bg-card text-foreground/80 hover:border-primary/50 hover:bg-accent hover:text-primary"
            : "text-muted-foreground/35 hover:text-muted-foreground"
          : "text-muted-foreground/65";
    return { menu: p.voiceMenu, voices, audioOn, playable, playing, paused, label, cls };
  }

  function lineState(g: PlayscriptGroup, line: DialogueLineView) {
    const key = `${conv.conversation_key}#${line.dialog_node_id}`;
    const changeKind = resolveLineChangeKind(line);
    const priChange = line.change?.kind ?? null;
    const secChange = line.secondary?.change?.kind ?? null;
    const isTarget = p.highlightedLineKey === key;
    const spot =
      selectedSpeakers.size > 0 &&
      line.speaker_name != null &&
      selectedSpeakers.has(line.speaker_name);
    const spotColor = spot && line.speaker_name ? speakerColors.get(line.speaker_name) : undefined;
    const isPinned = hasSecondary && pinnedRowIdx === line.seq_idx;
    const isHovered = hasSecondary && !isPinned && hoveredRowIdx === line.seq_idx;
    const playing = p.voicePlayer?.isLinePlayingOrLoading(key) ?? false;
    const hasVoiceBtn =
      !g.isChoice && !p.showTechIds && (line.voices?.length ?? 0) > 0 && p.voiceMenu !== undefined;
    const tone =
      changesMode && changeKind === "modified"
        ? "border-l-diff-mod-border bg-diff-mod/25"
        : changesMode && changeKind === "added"
          ? "border-l-diff-add-border bg-diff-add/25"
          : isTarget
            ? "border-l-primary bg-accent/55"
            : isPinned
              ? "border-l-primary bg-accent/50"
              : playing
                ? "border-l-primary/70 bg-accent/30"
                : spot
                  ? "border-l-[var(--spot-color)] bg-surface-subtle"
                  : g.isPairedExit
                    ? isHovered
                      ? "border-l-border bg-accent/25"
                      : "border-l-border bg-surface-subtle/80"
                    : g.isChoice
                      ? isHovered
                        ? "border-l-primary/50 bg-accent/35"
                        : "border-l-primary/40 bg-accent/25"
                      : isHovered
                        ? "border-l-transparent bg-accent/25"
                        : "border-l-transparent hover:bg-surface-subtle/60";
    return {
      key,
      changeKind,
      priChange,
      secChange,
      showSecBadge: !g.isChoice && changesMode && secChange !== null,
      isTarget,
      spotColor: !changesMode && spot && spotColor && !isTarget ? spotColor : "var(--primary)",
      isPinned,
      playing,
      hasVoiceBtn,
      tone,
    };
  }

  function actionProps(line: DialogueLineView) {
    const ck = conv.conversation_key;
    const nid = line.dialog_node_id;
    const copyLineId = `line:${ck}:${nid}`;
    const txt =
      hasSecondary && line.secondary?.text
        ? `${line.text ?? ""}\n${line.secondary.text}`
        : (line.text ?? "");
    return {
      copiedId: p.copiedId,
      copyLineId,
      copyLinkId: `link:${ck}:${nid}`,
      onCopyLine: () => p.onCopyLine(copyLineId, txt),
      onCopyPermalink: () => p.onCopyPermalink(ck, nid),
      onOpenHistory: () =>
        p.onOpenHistory({
          textKey: line.text_key,
          textSource: "TextMap",
          locale: p.locale,
          secondaryLocale: p.secondaryLocale,
          channel: p.channel,
        }),
    };
  }
</script>

<svelte:window
  onresize={() => {
    if (typeof window !== "undefined" && window.innerWidth < 768)
      [hoveredRowIdx, pinnedRowIdx] = [null, null];
  }}
/>

{#snippet renderSpeaker(g: PlayscriptGroup, side: "primary" | "secondary", hasSec: boolean)}
  {const isPri = $derived(side === "primary")}
  {#if isPri || p.secondaryLocale !== null}
    <SpeakerHeader
      channel={p.channel}
      speakerName={isPri ? g.speakerName : g.secondarySpeakerName}
      spotlightSpeakerName={isPri ? undefined : g.speakerName}
      overrideSpeakerName={isPri ? g.overrideSpeakerName : g.secondaryOverrideSpeakerName}
      titleSpeakerName={isPri ? g.titleSpeakerName : g.secondaryTitleSpeakerName}
      locale={isPri ? p.locale : p.secondaryLocale!}
      secondaryLocale={isPri ? p.secondaryLocale : p.locale}
      accentColor={isPri ? spotColorOf(g.speakerName) : undefined}
      showMutedDot={isPri && speakerColors.size > 0 && g.speakerName !== null}
      hideNarratorFallback={isPri ? hasSec : true}
      onOpenSpeakerMenu={speakerMenuHandler(g)}
    />
  {/if}
{/snippet}

{#snippet renderVoiceButton(line: DialogueLineView, key: string)}
  {const vb = $derived(voiceBtnInfo(line, key))}
  {#if vb !== null}
    <button
      type="button"
      aria-haspopup="dialog"
      aria-expanded="false"
      data-voice-playing={vb.playing ? "true" : undefined}
      data-voice-active={vb.playing || vb.paused ? "true" : undefined}
      data-voice-playable={vb.audioOn ? (vb.playable ? "true" : "false") : undefined}
      onpointerenter={(e) =>
        e.pointerType === "mouse" &&
        vb.menu.preview(e.currentTarget, { lineKey: key, voices: vb.voices })}
      onpointerleave={(e) => e.pointerType === "mouse" && vb.menu.scheduleClose(e.currentTarget)}
      onfocusin={(e) =>
        e.currentTarget.matches(":focus-visible") &&
        vb.menu.preview(e.currentTarget, { lineKey: key, voices: vb.voices })}
      onfocusout={(e) => vb.menu.scheduleClose(e.currentTarget, e.relatedTarget)}
      onclick={(e) =>
        vb.menu.open(e.currentTarget, { lineKey: key, voices: vb.voices }, e.detail === 0)}
      aria-label={vb.label}
      title={vb.playing || vb.paused || (vb.audioOn && !vb.playable) ? vb.label : undefined}
      class={cn("ui-icon-btn border-transparent bg-transparent", vb.cls)}
    >
      {#if vb.audioOn && !vb.playable}
        <VolumeOff class="size-3.5" aria-hidden="true" />
      {:else}
        <Volume2
          class={cn("size-3.5", vb.playing && "motion-safe:animate-pulse")}
          aria-hidden="true"
        />
      {/if}
    </button>
  {/if}
{/snippet}

{#snippet renderLineBody(line: DialogueLineView, side: "primary" | "secondary")}
  {const isPri = $derived(side === "primary")}
  {const src = $derived(isPri ? line : (line.secondary ?? null))}
  {const lang = $derived(isPri ? primaryLang : secondaryLang)}
  {#if src !== null && (isPri || (src.text ?? "").length > 0)}
    {const change = $derived(changesMode ? (src.change ?? null) : null)}
    {const text = $derived(src.text ?? "")}
    {#if change?.kind === "modified" && diffDisplayMode === "diff" && (change.diff?.length ?? 0) > 0}
      <DiffView
        blocks={change.diff ?? []}
        {text}
        rubies={src.rubies ?? []}
        oldRubies={change.old_rubies}
        {lang}
      />
    {:else}
      <div {lang} class="text-sm leading-relaxed text-foreground">
        <AnnotatedText {text} rubies={src.rubies ?? []} />
      </div>
    {/if}
  {:else if p.secondaryLocale !== null}
    <p class="text-xs text-muted-foreground italic">
      {i18n.fmt(i18n.t.search.results.noSecondary, { locale: p.secondaryLocale })}
    </p>
  {/if}
{/snippet}

{#snippet renderEdges(
  line: DialogueLineView,
  hints: readonly ExitSinkHint[],
  side: "primary" | "secondary",
  includeBack = true,
)}
  {#if includeBack && (line.back_edge_ids?.length ?? 0) > 0}
    <div class="mt-1 flex flex-wrap items-center gap-1.5">
      {#each line.back_edge_ids ?? [] as targetId (`b-${line.dialog_node_id}-${targetId}`)}
        <button
          type="button"
          onclick={() => p.onJumpToNode(conv.conversation_key, targetId)}
          class="ui-chip rounded-md border-border px-2 py-0.5 font-mono font-medium text-primary hover:border-primary/50 hover:bg-accent"
        >
          <Undo2 class="size-3" aria-hidden="true" /><span>
            {i18n.fmt(dt.reader.backEdgeJump, { node: targetId })}
          </span>
        </button>
      {/each}
    </div>
  {/if}
  {#if hints.length > 0}
    <div class="mt-1 flex flex-wrap items-center gap-1.5">
      {#each hints as hint (`e-${side}-${hint.targetNodeId}`)}
        {const lbl = $derived(
          (side === "secondary" ? hint.secondaryText || hint.text : hint.text) ||
            `#${hint.targetNodeId}`,
        )}
        <button
          type="button"
          onclick={() => p.onJumpToNode(conv.conversation_key, hint.targetNodeId)}
          class="ui-chip rounded-md px-2 py-0.5 text-muted-foreground hover:border-primary/40 hover:text-primary"
        >
          <CornerDownRight class="size-3 shrink-0" aria-hidden="true" />
          <span lang={side === "secondary" ? secondaryLang : primaryLang}>
            {i18n.fmt(dt.reader.orExitHint, { text: lbl })}
          </span>
        </button>
      {/each}
    </div>
  {/if}
{/snippet}

{#snippet renderChangeBadge(changeKind: "added" | "modified" | null)}
  {#if changesMode && changeKind !== null}
    <StatusBadge tone={changeKind === "added" ? "add" : "mod"} size="xs">
      {changeKind === "added"
        ? i18n.t.search.results.changeAdded
        : i18n.t.search.results.changeModified}
    </StatusBadge>
  {/if}
{/snippet}

<article
  id={`conv-${conv.conversation_key}`}
  tabindex="-1"
  data-conversation-key={conv.conversation_key}
  class="ui-scroll-target flex flex-col gap-2 rounded-xl border border-border-subtle bg-card/70 px-3.5 py-3 transition-colors sm:px-4"
>
  {#if p.showConversationHeader || p.showTechIds}
    <header
      class="flex flex-wrap items-center justify-between gap-2 border-b border-border-subtle pb-2 text-xs text-muted-foreground"
    >
      <div class="flex flex-wrap items-center gap-2 font-mono">
        {#if conv.talk_id != null}<span lang="en">talk:{conv.talk_id}</span>{/if}
        {#if conv.talk_type}<span lang="en" class="archival-code">{conv.talk_type}</span>{/if}
        <span lang="en" class="text-[11px] opacity-80">{conv.conversation_key}</span>
      </div>
      <AppLink
        href={convHref}
        aria-label={dt.reader.openConversation}
        title={dt.reader.openConversation}
        class="archival-icon-btn hover:border-primary/40 hover:text-primary"
      >
        <ArrowUpRight class="size-3.5" aria-hidden="true" />
      </AppLink>
    </header>
  {/if}

  {#if showMetaStrip}
    <div class="flex flex-wrap items-center gap-1.5 border-b border-border-subtle/70 pb-2 text-xs">
      {#if originText !== null}
        <span
          lang={conv.origin_kind == null ? primaryLang : undefined}
          class={cn(
            "archival-pill py-0.5 font-medium",
            conv.origin_kind === "gift_set"
              ? "border-primary/35 bg-accent/45 text-accent-foreground"
              : conv.origin_kind !== "narrator" && "border-border text-foreground",
          )}
        >
          {originText}
        </span>
      {/if}
      {#each conv.conditions ?? [] as cond, cIdx (`c:${conv.conversation_key}:${cond.kind}:${cond.quest_id ?? ""}:${cond.level ?? ""}:${cond.label ?? ""}:${cIdx}`)}
        {const sc = $derived(resolveCond(cond))}
        {#if sc !== null}
          {const Icon = $derived(sc.icon)}
          {#if sc.href}
            <AppLink href={sc.href} class="archival-pill bg-card py-0.5">
              <Icon class="size-3 shrink-0" aria-hidden="true" /><span>{sc.text}</span>
            </AppLink>
          {:else}
            <span class="archival-pill py-0.5 tabular-nums">
              <Icon class="size-3 shrink-0" aria-hidden="true" /><span>{sc.text}</span>
            </span>
          {/if}
        {/if}
      {/each}
    </div>
  {/if}

  <div {@attach attachBilingualRows} class="flex flex-col gap-3">
    {#each groups as group, gIdx (group.id)}
      {const depth = $derived(Math.min(group.branchDepth, 4))}
      {#if gIdx > 0 && group.lines[0] !== undefined && dividers.has(group.lines[0].dialog_node_id)}
        <hr class="my-1.5 border-0 border-t border-dashed border-border-subtle" />
      {/if}
      <div
        class={cn(
          "flex flex-col gap-1.5",
          depth > 0 && "border-l-2 border-border pl-3",
          DEPTH_MARGIN[depth],
        )}
      >
        {#if !group.isChoice}
          {const hasSec = $derived(hasSecondary && hasSecSpeaker(group))}
          <div
            class={cn(
              "border-l-2 border-transparent px-2.5",
              hasSecondary && ["flex flex-col gap-1 md:grid md:gap-0", bilingualGrid],
            )}
          >
            <div class={hasSecondary ? "min-w-0 md:pr-4" : undefined}>
              {@render renderSpeaker(group, "primary", hasSec)}
            </div>
            {#if hasSecondary}
              {#if hasSec}
                <div
                  class="min-w-0 opacity-80 md:border-l md:border-border-subtle md:pl-4 md:opacity-100"
                >
                  {@render renderSpeaker(group, "secondary", true)}
                </div>
              {:else}
                <div class="hidden md:block"></div>
              {/if}
              {#if !p.showTechIds}<div class="hidden md:block" aria-hidden="true"></div>{/if}
            {/if}
          </div>
        {/if}

        <div class="flex flex-col gap-1">
          {#each group.lines as line, lIdx (`${conv.conversation_key}:${line.dialog_node_id}:${line.seq_idx}`)}
            {#if lIdx > 0 && dividers.has(line.dialog_node_id)}
              <hr class="my-1.5 border-0 border-t border-dashed border-border-subtle" />
            {/if}
            {const st = $derived(lineState(group, line))}
            <div
              id={p.duplicateNodeIds?.has(line.dialog_node_id)
                ? undefined
                : `node-${line.dialog_node_id}`}
              tabindex="-1"
              data-conv-key={conv.conversation_key}
              data-node-id={String(line.dialog_node_id)}
              data-bilingual-row={hasSecondary ? line.seq_idx : undefined}
              data-pinned={st.isPinned ? "true" : undefined}
              data-voice-playing={st.playing ? "true" : undefined}
              class={cn(
                "ui-scroll-target group/line relative rounded-lg border-l-2 px-2.5 py-1.5 transition-colors",
                st.tone,
                st.isTarget && "border-l-primary ring-2 ring-primary/60",
              )}
              style:--spot-color={st.spotColor}
            >
              {#if group.isChoice}
                <div class="mb-1 flex flex-wrap items-center justify-between gap-2">
                  <div class="flex items-center gap-1.5">
                    <CornerDownRight
                      class={cn(
                        "size-3.5",
                        group.isPairedExit ? "text-muted-foreground" : "text-primary",
                      )}
                      aria-hidden="true"
                    />
                    <span
                      class={cn(
                        "archival-pill bg-card font-medium",
                        group.isPairedExit
                          ? "border-border text-muted-foreground"
                          : "border-primary/30 text-primary",
                      )}
                    >
                      {dt.reader.choiceBadge}
                    </span>
                    {@render renderChangeBadge(st.changeKind)}
                    {@render renderVoiceButton(line, st.key)}
                  </div>
                  {#if !p.showTechIds}<DialogueLineActions
                      {...actionProps(line)}
                      mode="choice"
                    />{/if}
                </div>
              {/if}

              <div
                class={cn(
                  "flex items-start gap-2",
                  hasSecondary && ["md:grid md:gap-0", bilingualGrid],
                )}
              >
                {#if hasSecondary && p.secondaryLocale !== null}
                  <div class="flex min-w-0 flex-1 flex-col gap-1.5 md:contents">
                    <div class="flex min-w-0 flex-col gap-1 md:pr-4">
                      {#if !group.isChoice && changesMode && st.priChange !== null}<div>
                          {@render renderChangeBadge(st.priChange)}
                        </div>{/if}
                      {@render renderLineBody(line, "primary")}
                      <div class="hidden md:block">
                        {@render renderEdges(line, group.exitHints, "primary")}
                      </div>
                    </div>
                    <div
                      class="flex min-w-0 flex-col gap-1 rounded-md border border-border-subtle bg-surface-subtle/70 px-2.5 py-1.5 md:rounded-none md:border-0 md:border-l md:border-border-subtle md:bg-transparent md:px-0 md:py-0 md:pl-4"
                    >
                      <div
                        class={cn(
                          "items-center gap-1.5",
                          st.showSecBadge ? "flex" : "flex md:hidden",
                        )}
                      >
                        <span
                          lang="en"
                          class="font-mono text-[10px] font-medium text-muted-foreground md:hidden"
                        >
                          {p.secondaryLocale}
                        </span>
                        {#if st.showSecBadge}{@render renderChangeBadge(st.secChange)}{/if}
                      </div>
                      {@render renderLineBody(line, "secondary")}
                      <div class="hidden md:block">
                        {@render renderEdges(line, group.exitHints, "secondary", false)}
                      </div>
                    </div>
                    <div class="md:hidden">
                      {@render renderEdges(line, group.exitHints, "primary")}
                    </div>
                  </div>
                  {#if !p.showTechIds}
                    <div
                      class={cn(
                        "shrink-0 items-start justify-end",
                        st.hasVoiceBtn ? "flex" : "hidden md:flex",
                      )}
                    >
                      {#if !group.isChoice}{@render renderVoiceButton(line, st.key)}{/if}
                    </div>
                  {/if}
                {:else}
                  <div class="min-w-0 flex-1">
                    {#if !group.isChoice && changesMode && st.changeKind !== null}<div class="mb-1">
                        {@render renderChangeBadge(st.changeKind)}
                      </div>{/if}
                    {@render renderLineBody(line, "primary")}
                    {@render renderEdges(line, group.exitHints, "primary")}
                  </div>
                  {#if st.hasVoiceBtn}<div class="shrink-0">
                      {@render renderVoiceButton(line, st.key)}
                    </div>{/if}
                {/if}
              </div>

              {#if p.showTechIds}
                {const voices = $derived(orderVoiceRefs(line.voices))}
                {const langOpts = $derived(
                  buildVoiceLangOptions(p.voiceConfig, voiceAudio, voices),
                )}
                <div class="mt-1.5 flex flex-col gap-1.5 border-t border-border-subtle/70 pt-1.5">
                  <div class="flex flex-wrap items-center justify-between gap-2">
                    <div class="flex min-w-0 flex-wrap items-center gap-1">
                      <code lang="en" class="archival-code py-0.5">#{line.dialog_node_id}</code>
                      <code lang="en" class="archival-code py-0.5">{line.text_key}</code>
                    </div>
                    <div class="flex shrink-0 items-center gap-1.5">
                      {#if langOpts.length > 0 && p.voicePlayer !== undefined}
                        <SegmentedToggle
                          options={langOpts}
                          value={p.voicePlayer.resolveLineLang(st.key, voices) ?? ""}
                          onSelect={(lang) => p.voicePlayer?.selectLanguage(lang, st.key)}
                          ariaLabel={dt.voice.languageGroupLabel}
                          size="xs"
                          allowReselect
                        />
                      {/if}
                      <DialogueLineActions {...actionProps(line)} />
                    </div>
                  </div>
                  {#if voices.length > 0}
                    <VoiceRefsList
                      lineKey={st.key}
                      {voices}
                      voiceConfig={p.voiceConfig}
                      {voiceAudio}
                      voicePlayer={p.voicePlayer}
                      copiedId={p.copiedId}
                      copyIdPrefix={`voice:${conv.conversation_key}:${line.dialog_node_id}`}
                      onCopyPath={p.onCopyLine}
                      hideLanguageSwitcher
                      variant="inline"
                    />
                  {/if}
                </div>
              {:else if !group.isChoice}
                <DialogueLineActions
                  {...actionProps(line)}
                  mode="floating"
                  hasVoiceButton={st.hasVoiceBtn}
                />
              {/if}
            </div>
          {/each}
        </div>
      </div>
    {/each}
  </div>
</article>
