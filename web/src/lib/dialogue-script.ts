import type {
  CollectionSpeakerBreakdown,
  ConversationView,
  DialogueChangelogEntry,
  DialogueLineView,
  DialogueVoiceRefView,
  FlatCollectionContent,
  QuestCollectionContent,
  RedactedTalkView,
  RedactedVoiceCueView,
  SubquestView,
  SubtitleView,
} from "@/generated/types";
import type { Messages, UiLang } from "@/lib/i18n.svelte.ts";
import type { FormattedSpeakerSignals } from "@/lib/text-render.ts";

type BoundedContent = QuestCollectionContent | FlatCollectionContent;
type LineChangeKind = "added" | "modified" | null;
type SpeakerFields = {
  readonly speaker_name?: string | null;
  readonly override_speaker_name?: string | null;
  readonly title_speaker_name?: string | null;
};

export type ExitSinkHint = ReturnType<typeof prepareConversationLines>[number]["exitHints"][number];
export type PlayscriptGroup = ReturnType<typeof groupConversationLines>[number];
export type CoalescedSubquestStep = ReturnType<typeof coalesceQuestSubquests>[number];
export type FlatScriptLine = ReturnType<typeof flattenBoundedScript>["lines"][number];
export type SubquestOutlineItem = ReturnType<typeof flattenBoundedScript>["outline"][number];
export type UnattachedOutlineSummary = NonNullable<
  ReturnType<typeof flattenBoundedScript>["unattachedSummary"]
>;
export type FlatRedactedLine = ReturnType<typeof flattenRedactedScript>["lines"][number];
export type MinimapLineEntry = FlatScriptLine | FlatRedactedLine;
export type MinimapModel = ReturnType<typeof buildMinimap>;

export const NEUTRAL_MINIMAP_BAND_COLOR = "var(--border)";
export const DEFAULT_REDACTED_AUTO_EXPAND_LIMIT = 3;

const HERO_MERGED_DIR = "VO_hero/heroine";
const HERO_MERGED_TOKEN = "hero/heroine";
const VOICE_TAKE_SUFFIX_RE = /^(?:\d+[a-z]?|[a-z])$/i;
const SPEAKER_PALETTE = [
  "oklch(0.58 0.16 252)",
  "oklch(0.60 0.15 162)",
  "oklch(0.64 0.16 48)",
  "oklch(0.58 0.16 302)",
  "oklch(0.60 0.17 18)",
  "oklch(0.58 0.14 210)",
  "oklch(0.62 0.15 128)",
  "oklch(0.60 0.16 342)",
  "oklch(0.64 0.14 86)",
  "oklch(0.56 0.15 276)",
  "oklch(0.58 0.13 188)",
  "oklch(0.60 0.14 32)",
] as const;

function pushMap<K, V>(map: Map<K, V[]>, key: K, value: V): void {
  const list = map.get(key);
  if (list) list.push(value);
  else map.set(key, [value]);
}

function resolveChangeKind(item: {
  readonly change?: { readonly kind?: string | null } | null;
  readonly secondary?: { readonly change?: { readonly kind?: string | null } | null } | null;
}): LineChangeKind {
  const [p, s] = [item.change?.kind ?? null, item.secondary?.change?.kind ?? null];
  return p === "modified" || s === "modified"
    ? "modified"
    : p === "added" || s === "added"
      ? "added"
      : null;
}

export const resolveLineChangeKind: (line: DialogueLineView) => LineChangeKind = resolveChangeKind;
export const resolveSubtitleChangeKind: (subtitle: SubtitleView) => LineChangeKind =
  resolveChangeKind;

export function buildSpeakerTooltip(
  signals: FormattedSpeakerSignals | null,
  uiLang: UiLang,
  t: Messages,
): string | undefined {
  if (!signals) return undefined;
  const sep = uiLang === "zh-Hans" ? "：" : ": ";
  const { speakerRoleLabel, speakerOverrideLabel, speakerTitleLabel } = t.search.results;
  const parts = (
    [
      [speakerRoleLabel, signals.primary],
      [speakerOverrideLabel, signals.override],
      [
        speakerTitleLabel,
        signals.title ??
          (signals.primary === null && signals.override === null ? signals.displayName : null),
      ],
    ] as const
  ).flatMap(([label, val]) => (val !== null ? [`${label}${sep}${val}`] : []));
  return parts.length ? parts.join(" · ") : undefined;
}

const sameSpeakerFields = (
  a: SpeakerFields | null | undefined,
  b: SpeakerFields | null | undefined,
) =>
  (a?.speaker_name ?? null) === (b?.speaker_name ?? null) &&
  (a?.override_speaker_name ?? null) === (b?.override_speaker_name ?? null) &&
  (a?.title_speaker_name ?? null) === (b?.title_speaker_name ?? null);

interface ExitHint {
  readonly targetNodeId: number;
  readonly text: string;
  readonly secondaryText: string | null;
}

const NO_HINTS: readonly ExitHint[] = [];

export function prepareConversationLines(lines: readonly DialogueLineView[]) {
  const n = lines.length;
  if (!n) return [];
  const idxByNode = new Map<number, number>();
  lines.forEach((l, i) => {
    if (!idxByNode.has(l.dialog_node_id)) idxByNode.set(l.dialog_node_id, i);
  });
  const fwdChildren: number[][] = Array.from({ length: n }, () => []);
  const parentCount = new Int32Array(n);
  lines.forEach((line, i) => {
    const seen = new Set<number>();
    for (const targetId of line.next_dialog_ids ?? []) {
      const targetIdx = idxByNode.get(targetId);
      if (targetIdx !== undefined && targetIdx > i && !seen.has(targetIdx)) {
        seen.add(targetIdx);
        fwdChildren[i]!.push(targetIdx);
        parentCount[targetIdx] = (parentCount[targetIdx] ?? 0) + 1;
      }
    }
  });
  const isExitSink = lines.map(
    (l, idx) =>
      Boolean(l.is_choice) && !fwdChildren[idx]!.length && !(l.back_edge_ids?.length ?? 0),
  );
  const hoisted = new Set<number>();
  const pairedExitsAfter = new Map<number, number[]>();
  const exitHintsByIndex = new Map<number, ExitHint[]>();

  for (let u = 0; u < n; u += 1) {
    const children = fwdChildren[u]!;
    if (children.length <= 1) continue;
    const sinks = children.filter((c) => isExitSink[c]);
    const nonSinks = children.filter((c) => !isExitSink[c]);
    if (nonSinks.length !== 1 || !sinks.length) continue;
    const contIdx = nonSinks[0]!;
    const canPair = Boolean(lines[contIdx]!.is_choice);
    for (const sinkIdx of sinks) {
      if (canPair && parentCount[sinkIdx] === 1) {
        hoisted.add(sinkIdx);
        pushMap(pairedExitsAfter, contIdx, sinkIdx);
      } else if ((parentCount[sinkIdx] ?? 0) > 1) {
        const sl = lines[sinkIdx]!;
        if (!exitHintsByIndex.get(contIdx)?.some((e) => e.targetNodeId === sl.dialog_node_id)) {
          pushMap(exitHintsByIndex, contIdx, {
            targetNodeId: sl.dialog_node_id,
            text: sl.text ?? "",
            secondaryText: sl.secondary?.text ?? null,
          });
        }
      }
    }
  }

  return lines.flatMap((line, i) => {
    if (hoisted.has(i)) return [];
    const displayDepth = line.branch_depth ?? 0;
    return [
      { line, isPairedExit: false, displayDepth, exitHints: exitHintsByIndex.get(i) ?? NO_HINTS },
      ...(pairedExitsAfter.get(i) ?? []).map((exitIdx) => ({
        line: lines[exitIdx]!,
        isPairedExit: true,
        displayDepth,
        exitHints: NO_HINTS,
      })),
    ];
  });
}

export function groupConversationLines(lines: readonly DialogueLineView[], hasSecondary: boolean) {
  const prepared = prepareConversationLines(lines);
  const makeGroup = (item: (typeof prepared)[number], i: number) => {
    const { line } = item;
    const s = line.secondary;
    return {
      id: `${line.conversation_key}#${line.dialog_node_id}#${i}`,
      isChoice: Boolean(line.is_choice),
      isPairedExit: item.isPairedExit,
      branchDepth: item.displayDepth,
      speakerName: line.speaker_name ?? null,
      overrideSpeakerName: line.override_speaker_name ?? null,
      titleSpeakerName: line.title_speaker_name ?? null,
      secondarySpeakerName: s?.speaker_name ?? null,
      secondaryOverrideSpeakerName: s?.override_speaker_name ?? null,
      secondaryTitleSpeakerName: s?.title_speaker_name ?? null,
      lines: [line] as DialogueLineView[],
      exitHints: item.exitHints,
    };
  };
  const groups: ReturnType<typeof makeGroup>[] = [];
  prepared.forEach((item, i) => {
    const { line } = item;
    const prev = groups.at(-1);
    const prevLine = prev?.lines.at(-1);
    if (
      prev &&
      prevLine &&
      !prevLine.is_choice &&
      !line.is_choice &&
      !prev.isPairedExit &&
      !item.isPairedExit &&
      !prev.exitHints.length &&
      !item.exitHints.length &&
      !(prevLine.back_edge_ids?.length ?? 0) &&
      prev.branchDepth === item.displayDepth &&
      sameSpeakerFields(prevLine, line) &&
      (!hasSecondary || sameSpeakerFields(prevLine.secondary, line.secondary))
    ) {
      prev.lines.push(line);
    } else {
      groups.push(makeGroup(item, i));
    }
  });
  return groups;
}

const subquestLabel = (desc?: string, stepDesc?: string): string =>
  (desc ?? "").trim() || (stepDesc ?? "").trim();

export function coalesceQuestSubquests(subquests: readonly SubquestView[], hasSecondary: boolean) {
  const visible = subquests
    .map((sq) => ({
      sq,
      primaryRaw: subquestLabel(sq.desc, sq.step_desc),
      secondaryRaw:
        (hasSecondary && sq.secondary
          ? subquestLabel(sq.secondary.desc, sq.secondary.step_desc)
          : "") || null,
      hasContent: Boolean(
        sq.conversations?.length || sq.subtitles?.length || sq.redacted_talks?.length,
      ),
    }))
    .filter((item) => item.primaryRaw || item.hasContent);

  const makeStep = (
    owner: SubquestView,
    subquestIds: readonly number[],
    label: string,
    secondaryLabel: string | null,
    hasContent: boolean,
  ) => ({
    subquestId: owner.subquest_id,
    subquestIds,
    subOrder: owner.sub_order,
    label,
    secondaryLabel,
    hasContent,
    conversations: hasContent ? (owner.conversations ?? []) : [],
    subtitles: hasContent ? (owner.subtitles ?? []) : [],
    redactedTalks: hasContent ? (owner.redacted_talks ?? []) : [],
  });

  const steps: ReturnType<typeof makeStep>[] = [];
  for (let i = 0; i < visible.length;) {
    const first = visible[i]!;
    let j = i + 1;
    if (first.primaryRaw) {
      while (
        j < visible.length &&
        visible[j]!.primaryRaw === first.primaryRaw &&
        (!hasSecondary || visible[j]!.secondaryRaw === first.secondaryRaw)
      ) {
        j += 1;
      }
    }
    const run = visible.slice(i, j);
    const label = first.primaryRaw || `#${first.sq.sub_order}`;
    const contentIdx = run.flatMap((item, k) => (item.hasContent ? [k] : []));
    const slices = contentIdx.length
      ? contentIdx.map(
          (cIdx, pos) =>
            [
              run[cIdx]!.sq,
              pos === 0 ? 0 : contentIdx[pos - 1]! + 1,
              pos === contentIdx.length - 1 ? run.length : cIdx + 1,
              true,
            ] as const,
        )
      : ([[run[0]!.sq, 0, run.length, false]] as const);
    for (const [owner, start, end, hasContent] of slices) {
      steps.push(
        makeStep(
          owner,
          run.slice(start, end).map((r) => r.sq.subquest_id),
          label,
          first.secondaryRaw,
          hasContent,
        ),
      );
    }
    i = j;
  }
  return steps;
}

export function interleaveSubquestContent(
  conversations: readonly ConversationView[],
  subtitles: readonly SubtitleView[],
) {
  const toConv = (conversation: ConversationView) => ({
    kind: "conversation" as const,
    key: `conv:${conversation.conversation_key}`,
    conversation,
  });
  const toSub = (subtitle: SubtitleView) => ({
    kind: "subtitle" as const,
    key: `sub:${subtitle.cutscene_id}:${subtitle.text_key}`,
    subtitle,
  });
  if (!subtitles.length) return conversations.map(toConv);

  const end: SubtitleView[] = [];
  const slots = new Map<number, SubtitleView[]>();
  for (const sub of subtitles) {
    const target = sub.after_conv_seq_idx;
    if (target == null) {
      end.push(sub);
    } else {
      let [bestIdx, bestSeq] = [-1, -Infinity];
      if (target >= 0) {
        conversations.forEach((c, i) => {
          const seq = c.seq_idx ?? 0;
          if (seq <= target && seq >= bestSeq) [bestIdx, bestSeq] = [i, seq];
        });
      }
      pushMap(slots, bestIdx, sub);
    }
  }
  const sortSlot = (list: readonly SubtitleView[] | undefined) =>
    (list ?? [])
      .toSorted((a, b) => (a.after_conv_seq_idx ?? Infinity) - (b.after_conv_seq_idx ?? Infinity))
      .map(toSub);
  return [
    ...sortSlot(slots.get(-1)),
    ...conversations.flatMap((c, i) => [toConv(c), ...sortSlot(slots.get(i))]),
    ...end.map(toSub),
  ];
}

const duplicatesFromCounts = (counts: ReadonlyMap<number, number>): ReadonlySet<number> =>
  new Set([...counts.entries()].filter(([, c]) => c > 1).map(([id]) => id));

export function findDuplicateConversationNodeIds(
  conversations: readonly ConversationView[],
): ReadonlySet<number> {
  const counts = new Map<number, number>();
  for (const conv of conversations) {
    for (const line of conv.lines ?? []) {
      counts.set(line.dialog_node_id, (counts.get(line.dialog_node_id) ?? 0) + 1);
    }
  }
  return duplicatesFromCounts(counts);
}

const countRedactedLines = (talks: readonly RedactedTalkView[]): number =>
  talks.reduce((acc, t) => acc + (t.line_count ?? t.lines?.length ?? 0), 0);

export function flattenBoundedScript(content: BoundedContent) {
  const nodeCounts = new Map<number, number>();
  const changedLineIndices: number[] = [];
  const speakerLineIndices = new Map<string, number[]>();
  const subquestIdToAnchorId = new Map<number, number>();
  let [nextIdx, addedCount, modifiedCount] = [0, 0, 0];

  const tally = (kind: LineChangeKind) => {
    if (kind === "added") addedCount += 1;
    else if (kind === "modified") modifiedCount += 1;
  };
  const collectSubs = (subs: readonly SubtitleView[] | undefined, subquestId: number | null) =>
    (subs ?? []).flatMap((sub) => {
      const changeKind = resolveChangeKind(sub);
      if (!changeKind) return [];
      tally(changeKind);
      return [{ domId: `subtitle-${sub.cutscene_id}-${sub.text_key}`, subquestId, changeKind }];
    });
  const collectConv = (
    conv: ConversationView,
    subquestId: number | null,
    subquestLabel: string | null,
    isUnattached: boolean,
  ) =>
    prepareConversationLines(conv.lines ?? []).map(({ line }) => {
      const globalIndex = nextIdx++;
      const changeKind = resolveChangeKind(line);
      if (changeKind) {
        changedLineIndices.push(globalIndex);
        tally(changeKind);
      }
      nodeCounts.set(line.dialog_node_id, (nodeCounts.get(line.dialog_node_id) ?? 0) + 1);
      if (line.speaker_name) pushMap(speakerLineIndices, line.speaker_name, globalIndex);
      return {
        globalIndex,
        convKey: conv.conversation_key,
        nodeId: line.dialog_node_id,
        line,
        subquestId,
        subquestLabel,
        isUnattached,
        changeKind,
      };
    });

  const isQuest = content.content_kind === "quest";
  const steps: readonly CoalescedSubquestStep[] = isQuest
    ? coalesceQuestSubquests(content.subquests ?? [], content.secondary_locale != null)
    : [];
  const stepData = steps.map((step) => {
    step.subquestIds.forEach((id) => subquestIdToAnchorId.set(id, step.subquestId));
    const start = nextIdx;
    const stepLines = step.conversations.flatMap((c) =>
      collectConv(c, step.subquestId, step.label, false),
    );
    const stepSubs = collectSubs(step.subtitles, step.subquestId);
    const lineCount = nextIdx - start;
    const redactedLineCount = countRedactedLines(step.redactedTalks);
    return {
      stepLines,
      stepSubs,
      outline: {
        subquestId: step.subquestId,
        subOrder: step.subOrder,
        label: step.label,
        secondaryLabel: step.secondaryLabel,
        lineCount,
        subtitleCount: step.subtitles.length,
        redactedLineCount,
        hasDialogue: lineCount > 0 || step.subtitles.length > 0 || redactedLineCount > 0,
        firstLineIndex: lineCount > 0 ? start : null,
      },
    };
  });
  const unConvs = isQuest ? (content.unattached_conversations ?? []) : [];
  const unStart = nextIdx;
  const lines = isQuest
    ? [
        ...stepData.flatMap((d) => d.stepLines),
        ...unConvs.flatMap((c) => collectConv(c, null, null, true)),
      ]
    : (content.conversations ?? []).flatMap((c) => collectConv(c, null, null, false));
  const unSubCount = isQuest ? (content.unattached_subtitles?.length ?? 0) : 0;
  const unRed = isQuest ? (content.unattached_redacted_talks ?? []) : [];
  const unattachedSummary =
    isQuest && (unConvs.length || unSubCount || unRed.length)
      ? {
          convCount: unConvs.length,
          lineCount: nextIdx - unStart,
          subtitleCount: unSubCount,
          redactedTalkCount: unRed.length,
          redactedLineCount: countRedactedLines(unRed),
        }
      : null;
  const changedSubtitles = isQuest
    ? [...stepData.flatMap((d) => d.stepSubs), ...collectSubs(content.unattached_subtitles, null)]
    : [];
  const total = Math.max(1, lines.length);
  return {
    steps,
    subquestIdToAnchorId,
    lines,
    duplicateNodeIds: duplicatesFromCounts(nodeCounts),
    outline: stepData.map(({ outline: o }) => ({
      ...o,
      fraction: o.firstLineIndex !== null ? o.firstLineIndex / total : 0,
    })),
    unattachedSummary,
    changedLineIndices,
    changedSubtitles,
    addedCount,
    modifiedCount,
    speakerLineIndices: speakerLineIndices as ReadonlyMap<string, readonly number[]>,
  };
}

function assignPaletteColors(
  rankedKeys: readonly string[],
  selected: readonly string[],
  hovered: string | null,
): ReadonlyMap<string, string> {
  const map = new Map<string, string>(
    rankedKeys.slice(0, SPEAKER_PALETTE.length).map((k, i) => [k, SPEAKER_PALETTE[i]!]),
  );
  const active = new Set(selected.flatMap((k) => (map.has(k) ? [map.get(k)!] : [])));
  let idx = 0;
  const pick = (): string => {
    for (let step = 0; step < SPEAKER_PALETTE.length; step += 1) {
      const cand = SPEAKER_PALETTE[(idx + step) % SPEAKER_PALETTE.length]!;
      if (!active.has(cand)) {
        idx = (idx + step + 1) % SPEAKER_PALETTE.length;
        active.add(cand);
        return cand;
      }
    }
    return SPEAKER_PALETTE[idx++ % SPEAKER_PALETTE.length]!;
  };
  for (const key of hovered !== null ? [...selected, hovered] : selected) {
    if (!map.has(key)) map.set(key, pick());
  }
  return map;
}

export const assignSpeakerColors = (
  speakers: readonly CollectionSpeakerBreakdown[],
  selectedSpeakers: readonly string[],
  hoveredSpeaker: string | null = null,
): ReadonlyMap<string, string> =>
  assignPaletteColors(
    speakers.filter((sp) => !sp.is_metadata_fallback).map((sp) => sp.name),
    selectedSpeakers,
    hoveredSpeaker,
  );

export const assignVoiceCueColors = (
  cues: readonly Pick<RedactedVoiceCueView, "voice_dir" | "voice_token">[],
  selectedCueKeys: readonly string[],
  hoveredCueKey: string | null = null,
): ReadonlyMap<string, string> =>
  assignPaletteColors(cues.map(voiceCueKey), selectedCueKeys, hoveredCueKey);

export function buildSpeakerSparklines(
  totalLines: number,
  speakerLineIndices: ReadonlyMap<string, readonly number[]>,
  binCount = 28,
): ReadonlyMap<string, readonly number[]> {
  const result = new Map<string, readonly number[]>();
  if (totalLines <= 0 || binCount <= 0) return result;
  for (const [speaker, indices] of speakerLineIndices) {
    const counts = new Array<number>(binCount).fill(0);
    let maxCount = 0;
    for (const idx of indices) {
      const bin = Math.min(binCount - 1, Math.floor((idx / totalLines) * binCount));
      maxCount = Math.max(maxCount, (counts[bin] = (counts[bin] ?? 0) + 1));
    }
    result.set(
      speaker,
      counts.map((c) => (c ? Math.max(0.24, c / Math.max(1, maxCount)) : 0)),
    );
  }
  return result;
}

interface MinimapTick {
  readonly posFrac: number;
  readonly kind: "added" | "modified";
  readonly convKey: string;
  readonly nodeId: number;
  readonly visibleIndex: number;
}

function buildMinimap<
  T extends {
    readonly subquestId: number | null;
    readonly subquestLabel: string | null;
    readonly isUnattached: boolean;
  },
>(
  visibleLines: readonly T[],
  colors: ReadonlyMap<string, string>,
  selected: ReadonlySet<string>,
  hovered: string | null,
  forEachKey: (line: T, emit: (key: string, label?: string) => void) => void,
  changeTicks: readonly MinimapTick[] = [],
) {
  const total = visibleLines.length;
  const bands: Array<{
    startFrac: number;
    endFrac: number;
    color: string;
    isMuted: boolean;
    speakerName: string | null;
  }> = [];
  const focus = new Set(hovered !== null ? [...selected, hovered] : selected);
  const hasFocus = focus.size > 0;
  const slotCount = Math.min(total, 140);

  for (let slot = 0; slot < slotCount; slot += 1) {
    const startIdx = Math.floor((slot / slotCount) * total);
    const endIdx = Math.max(startIdx + 1, Math.floor(((slot + 1) / slotCount) * total));
    const counts = new Map<string, number>();
    const labels = new Map<string, string>();
    let [focusedKey, focusedBest]: [string | null, number] = [null, 0];
    for (let i = startIdx; i < endIdx; i += 1) {
      forEachKey(visibleLines[i]!, (key, label) => {
        const next = (counts.get(key) ?? 0) + 1;
        counts.set(key, next);
        if (label !== undefined) labels.set(key, label);
        if (hasFocus && focus.has(key) && next > focusedBest)
          [focusedKey, focusedBest] = [key, next];
      });
    }
    let chosenKey: string | null = focusedKey;
    if (chosenKey === null && !hasFocus) {
      let best = 0;
      for (const [key, cnt] of counts) {
        if (cnt > best) [chosenKey, best] = [key, cnt];
      }
    }
    const isMuted = hasFocus && chosenKey === null;
    const color =
      chosenKey === null
        ? NEUTRAL_MINIMAP_BAND_COLOR
        : (colors.get(chosenKey) ?? (hasFocus ? "var(--primary)" : NEUTRAL_MINIMAP_BAND_COLOR));
    const speakerName = chosenKey !== null ? (labels.get(chosenKey) ?? chosenKey) : null;
    const [startFrac, endFrac] = [slot / slotCount, (slot + 1) / slotCount];
    const prev = bands.at(-1);
    if (
      prev &&
      prev.color === color &&
      prev.isMuted === isMuted &&
      prev.speakerName === speakerName
    ) {
      prev.endFrac = endFrac;
    } else {
      bands.push({ startFrac, endFrac, color, isMuted, speakerName });
    }
  }

  let prevSub: number | null = null;
  let firstUnattached: number | null = null;
  const dividers = visibleLines.flatMap((item, i) => {
    if (firstUnattached === null && item.isUnattached) firstUnattached = i;
    if (item.subquestId === null || item.subquestId === prevSub) return [];
    prevSub = item.subquestId;
    return i > 0
      ? [
          {
            posFrac: i / total,
            label: item.subquestLabel ?? `#${item.subquestId}`,
            subquestId: item.subquestId,
          },
        ]
      : [];
  });
  return {
    totalVisibleLines: total,
    bands: bands as readonly (typeof bands)[number][],
    changeTicks: total ? changeTicks : [],
    dividers,
    unattachedStartFrac: firstUnattached !== null ? firstUnattached / total : null,
  };
}

export const buildMinimapModel = (
  visibleLines: readonly FlatScriptLine[],
  speakerColors: ReadonlyMap<string, string>,
  selectedSpeakers: ReadonlySet<string>,
  hoveredSpeaker: string | null,
  showChangeTicks: boolean,
): MinimapModel =>
  buildMinimap(
    visibleLines,
    speakerColors,
    selectedSpeakers,
    hoveredSpeaker,
    (item, emit) => {
      if (item.line.speaker_name) emit(item.line.speaker_name);
    },
    showChangeTicks
      ? visibleLines.flatMap((item, i) =>
          item.changeKind
            ? [
                {
                  posFrac: (i + 0.5) / visibleLines.length,
                  kind: item.changeKind,
                  convKey: item.convKey,
                  nodeId: item.nodeId,
                  visibleIndex: i,
                },
              ]
            : [],
        )
      : [],
  );

export const buildRedactedMinimapModel = (
  visibleLines: readonly FlatRedactedLine[],
  cueColors: ReadonlyMap<string, string>,
  selectedCueKeys: ReadonlySet<string>,
  hoveredCueKey: string | null,
): MinimapModel =>
  buildMinimap(visibleLines, cueColors, selectedCueKeys, hoveredCueKey, (line, emit) => {
    for (const key of line.cueKeys) {
      emit(
        key,
        line.primaryCueKey === key && line.primaryCueLabel !== null
          ? line.primaryCueLabel
          : undefined,
      );
    }
  });

export function groupChangelogEntries(entries: readonly DialogueChangelogEntry[]) {
  const updatedBounded: DialogueChangelogEntry[] = [];
  const unboundedPools: DialogueChangelogEntry[] = [];
  const newStandalone: DialogueChangelogEntry[] = [];
  const byChapter = new Map<number, DialogueChangelogEntry[]>();
  const byTag = new Map<string, DialogueChangelogEntry[]>();
  for (const e of entries) {
    if (!e.is_bounded) unboundedPools.push(e);
    else if (!e.is_new_collection) updatedBounded.push(e);
    else if (e.collection.chapter_id != null) pushMap(byChapter, e.collection.chapter_id, e);
    else if (e.collection.quest_tag) pushMap(byTag, e.collection.quest_tag, e);
    else newStandalone.push(e);
  }
  const sum = (list: readonly DialogueChangelogEntry[]) => ({
    totalNewLines: list.reduce((a, x) => a + x.new_line_count, 0),
    totalModifiedLines: list.reduce((a, x) => a + x.modified_line_count, 0),
    totalRedactedLines: list.reduce((a, x) => a + (x.redacted_line_count ?? 0), 0),
  });
  return {
    updatedBounded,
    newChapterGroups: [...byChapter.entries()].map(([chapterId, list]) => {
      const c = list[0]!.collection;
      return {
        chapterId,
        chapterNum: c.chapter_num ?? null,
        chapterTitle: c.chapter_title ?? null,
        questFamily: c.quest_family ?? null,
        entries: list,
        ...sum(list),
      };
    }),
    newTagGroups: [...byTag.entries()]
      .map(([tag, list]) => ({ tag, entries: list, ...sum(list) }))
      .toSorted((a, b) => b.entries.length - a.entries.length || a.tag.localeCompare(b.tag)),
    newStandalone,
    unboundedPools,
  };
}

export function matchesSpeakerQuery(
  speaker: Pick<CollectionSpeakerBreakdown, "name" | "override_variants" | "title_variants">,
  rawQuery: string,
): boolean {
  const q = rawQuery.trim().toLowerCase();
  return (
    !q ||
    [
      speaker.name,
      ...(speaker.override_variants ?? []).map((v) => v.name),
      ...(speaker.title_variants ?? []).map((v) => v.name),
    ].some((name) => name.toLowerCase().includes(q))
  );
}

function extractVoiceStemToken(stem: string): string {
  const tokens = stem.split("_").filter(Boolean);
  if (!tokens.length) return "";
  let idx = tokens.length - 1;
  while (idx > 0 && VOICE_TAKE_SUFFIX_RE.test(tokens[idx]!)) idx -= 1;
  if (idx > 0 && tokens[idx]!.toLowerCase() === "modal") idx -= 1;
  return tokens[idx]!;
}

export function parseVoiceCueToken(sourceFile: string): readonly [string, string] {
  const parts = sourceFile.split("/").filter(Boolean);
  if (!parts.length) return ["", ""];
  const stem = parts.at(-1)!;
  if (parts.length === 1) return ["", extractVoiceStemToken(stem)];
  if (parts.length === 2) {
    const tokens = stem.split("_").filter(Boolean);
    return [parts[0]!, tokens.length >= 2 && tokens[0]!.toLowerCase() === "vo" ? tokens[1]! : stem];
  }
  const parent = parts[parts.length - 2]!;
  const pLow = parent.toLowerCase();
  if (pLow.startsWith("npc_")) {
    const gp = parts[parts.length - 3]!;
    return [gp.toLowerCase() === "vo_npc" ? gp : parent, extractVoiceStemToken(stem)];
  }
  if (pLow !== "vo_npc" && pLow !== "vo_cs" && pLow.startsWith("vo_") && parent.length > 3) {
    return [parent, parent.slice(3)];
  }
  return [parent, extractVoiceStemToken(stem)];
}

export const voiceCueKey = (cue: Pick<RedactedVoiceCueView, "voice_dir" | "voice_token">): string =>
  `${cue.voice_dir}:${cue.voice_token}`;

export function extractNodeVoiceCues(voices: readonly DialogueVoiceRefView[] | undefined) {
  if (!voices?.length) return [];
  const makeCue = (voice_dir: string, voice_token: string, label?: string) => ({
    voice_dir,
    voice_token,
    key: `${voice_dir}:${voice_token}`,
    label: label ?? formatVoiceCueLabel({ voice_dir, voice_token }),
  });
  const seen = new Map<string, ReturnType<typeof makeCue>>();
  const addCue = (voice_dir: string, voice_token: string, label?: string) => {
    const cue = makeCue(voice_dir, voice_token, label);
    if (!seen.has(cue.key)) seen.set(cue.key, cue);
    return cue.key;
  };
  const heroByGroup = new Map<string, string[]>();
  const heroineByGroup = new Map<string, string[]>();

  for (const voice of voices) {
    const [dir, tok] = parseVoiceCueToken(voice.source_file);
    const key = addCue(dir, tok);
    const [dLow, tLow] = [dir.toLowerCase(), tok.toLowerCase()];
    if (dLow === "vo_hero" && tLow === "hero") pushMap(heroByGroup, "", key);
    else if (dLow === "vo_heroine" && tLow === "heroine") pushMap(heroineByGroup, "", key);
    else if (tLow === "hero") pushMap(heroByGroup, dLow, key);
    else if (tLow === "heroine") pushMap(heroineByGroup, dLow, key);
  }
  for (const [group, hKeys] of heroByGroup) {
    const heKeys = heroineByGroup.get(group);
    if (!heKeys?.length) continue;
    const dirs: string[] = [];
    for (const key of new Set([...hKeys, ...heKeys])) {
      const entry = seen.get(key);
      if (entry) dirs.push(entry.voice_dir);
      seen.delete(key);
    }
    const dir = group === "" ? HERO_MERGED_DIR : (dirs.sort()[0] ?? "");
    addCue(dir, HERO_MERGED_TOKEN, group === "" ? HERO_MERGED_DIR : undefined);
  }
  return [...seen.values()];
}

export const redactedTalkMatchesAnyVoiceCue = (
  talk: Pick<RedactedTalkView, "lines">,
  selectedCueKeys: ReadonlySet<string>,
): boolean =>
  !selectedCueKeys.size ||
  (talk.lines ?? []).some((l) =>
    extractNodeVoiceCues(l.voices).some((t) => selectedCueKeys.has(t.key)),
  );

export const redactedTalkMatchesVoiceCue = (
  talk: Pick<RedactedTalkView, "lines">,
  cue: Pick<RedactedVoiceCueView, "voice_dir" | "voice_token">,
): boolean => redactedTalkMatchesAnyVoiceCue(talk, new Set([voiceCueKey(cue)]));

export function getRedactedTalkVoiceCues(talk: Pick<RedactedTalkView, "lines">) {
  const counts = new Map<
    string,
    { token: ReturnType<typeof extractNodeVoiceCues>[number]; count: number }
  >();
  for (const line of talk.lines ?? []) {
    for (const token of extractNodeVoiceCues(line.voices)) {
      const cur = counts.get(token.key);
      if (cur) cur.count += 1;
      else counts.set(token.key, { token, count: 1 });
    }
  }
  return [...counts.values()]
    .toSorted(
      (a, b) =>
        b.count - a.count ||
        a.token.voice_dir.localeCompare(b.token.voice_dir) ||
        a.token.voice_token.localeCompare(b.token.voice_token),
    )
    .map(({ token, count }) => ({ ...token, count }));
}

export function resolveVoiceCueParam(
  cues: readonly RedactedVoiceCueView[],
  rawParam: string | null | undefined,
): string | null {
  const cleaned = rawParam?.trim();
  if (!cleaned) return null;
  const low = cleaned.toLowerCase();
  const hit =
    cues.find((c) => formatVoiceCueLabel(c) === cleaned || voiceCueKey(c) === cleaned) ??
    cues.find(
      (c) => formatVoiceCueLabel(c).toLowerCase() === low || voiceCueKey(c).toLowerCase() === low,
    );
  return hit ? voiceCueKey(hit) : null;
}

export function flattenRedactedScript(
  content: BoundedContent | null,
  steps: readonly CoalescedSubquestStep[],
) {
  const cueLineIndices = new Map<string, number[]>();
  const allTalkIds: number[] = [];
  const talks: Array<readonly [RedactedTalkView, number | null, string | null, boolean]> = !content
    ? []
    : content.content_kind === "quest"
      ? [
          ...steps.flatMap((s) =>
            s.redactedTalks.map((t) => [t, s.subquestId, s.label, false] as const),
          ),
          ...(content.unattached_redacted_talks ?? []).map((t) => [t, null, null, true] as const),
        ]
      : (content.redacted_talks ?? []).map((t) => [t, null, null, false] as const);

  let nextIdx = 0;
  const lines = talks.flatMap(([talk, subquestId, subquestLabel, isUnattached]) => {
    allTalkIds.push(talk.redacted_talk_id);
    return (talk.lines ?? []).map((line) => {
      const globalIndex = nextIdx++;
      const cues = extractNodeVoiceCues(line.voices);
      const primary = cues[0] ?? null;
      cues.forEach((cue) => pushMap(cueLineIndices, cue.key, globalIndex));
      return {
        globalIndex,
        redactedTalkId: talk.redacted_talk_id,
        lineSeqIdx: line.seq_idx,
        nodeId: line.dialog_node_id,
        domKey: `redacted-${talk.redacted_talk_id}-${line.dialog_node_id}-${line.seq_idx}`,
        cueKeys: cues.map((c) => c.key) as readonly string[],
        primaryCueKey: primary?.key ?? null,
        primaryCueLabel: primary?.label ?? null,
        subquestId,
        subquestLabel,
        isUnattached,
      };
    });
  });
  return {
    lines,
    cueLineIndices: cueLineIndices as ReadonlyMap<string, readonly number[]>,
    allTalkIds: allTalkIds as readonly number[],
  };
}

export function formatVoiceCueLabel(
  cue: Pick<RedactedVoiceCueView, "voice_dir" | "voice_token">,
): string {
  const [dir, tok] = [cue.voice_dir.trim(), cue.voice_token.trim()];
  if (!dir || !tok) return dir || tok;
  const [dLow, tLow] = [dir.toLowerCase(), tok.toLowerCase()];
  return dLow === `vo_${tLow}` || dLow === tLow ? dir : `${dir}/${tok}`;
}

export const shouldAutoExpandRedactedTalk = (
  talk: Pick<RedactedTalkView, "voiced_line_count" | "has_unredacted_speakers">,
): boolean => (talk.voiced_line_count ?? 0) > 0 || Boolean(talk.has_unredacted_speakers);

export const shouldInitiallyExpandRedactedTalk = (
  talk: Pick<RedactedTalkView, "voiced_line_count" | "has_unredacted_speakers">,
  totalTalkCount: number,
  maxAutoExpandCount = DEFAULT_REDACTED_AUTO_EXPAND_LIMIT,
): boolean => totalTalkCount <= maxAutoExpandCount && shouldAutoExpandRedactedTalk(talk);

const genderRank = (g: number | undefined): number => (g === 2 ? 0 : g === 1 ? 1 : 2);
export const orderVoiceRefs = (
  voices: readonly DialogueVoiceRefView[] | undefined,
): readonly DialogueVoiceRefView[] =>
  !voices || voices.length <= 1
    ? (voices ?? [])
    : voices.toSorted((a, b) => genderRank(a.gender) - genderRank(b.gender));

export function splitVoicePath(sourceFile: string) {
  const idx = sourceFile.lastIndexOf("/");
  return idx < 0
    ? { dir: "", filename: sourceFile }
    : { dir: sourceFile.slice(0, idx + 1), filename: sourceFile.slice(idx + 1) };
}

export function computeSpeakerVoicedBarPercents(
  newLineCount: number,
  newVoicedLineCount: number,
  maxSpeakerNewLines: number,
) {
  if (newLineCount <= 0 || maxSpeakerNewLines <= 0) return { totalPct: 0, voicedOfBarPct: 0 };
  const pct = (n: number, d: number) => Math.max(2, Math.min(100, Math.round((n / d) * 100)));
  const voiced = Math.max(0, Math.min(newLineCount, newVoicedLineCount));
  return {
    totalPct: pct(newLineCount, maxSpeakerNewLines),
    voicedOfBarPct: voiced ? pct(voiced, newLineCount) : 0,
  };
}

export function findNarratorDividerNodeIds(
  conv: Pick<ConversationView, "origin_kind" | "has_dialog_chains" | "lines">,
): ReadonlySet<number> {
  const lines = conv.lines ?? [];
  if (conv.origin_kind !== "narrator" || !conv.has_dialog_chains || lines.length <= 1)
    return new Set();
  const referenced = new Set(
    lines.flatMap((l) => (l.next_dialog_ids ?? []).filter((id) => id !== l.dialog_node_id)),
  );
  return new Set(
    lines
      .slice(1)
      .map((l) => l.dialog_node_id)
      .filter((id) => !referenced.has(id)),
  );
}

export const hasConversationMetaStrip = (
  c: Pick<ConversationView, "origin_kind" | "origin_label" | "conditions">,
): boolean =>
  c.origin_kind != null || Boolean(c.origin_label?.trim()) || (c.conditions?.length ?? 0) > 0;

export function getRedactedMetadataCast(
  talk: Pick<RedactedTalkView, "has_unredacted_speakers" | "metadata_speakers">,
  maxVisible = 5,
) {
  if (talk.has_unredacted_speakers) return null;
  const names = (talk.metadata_speakers ?? []).filter((n) => n.trim());
  if (!names.length) return null;
  const limit = Math.max(1, maxVisible);
  return { visible: names.slice(0, limit), overflowCount: Math.max(0, names.length - limit) };
}

export function mergeEntrySpeakerChips(
  entry: Pick<DialogueChangelogEntry, "added_speakers" | "modified_speakers">,
) {
  const byName = new Map<
    string,
    { addedCount: number; modifiedCount: number; isMetadataFallback: boolean }
  >();
  const addList = (list: DialogueChangelogEntry["added_speakers"], isMod: boolean) => {
    for (const sp of list ?? []) {
      const existing = byName.get(sp.name);
      const cur = existing ?? {
        addedCount: 0,
        modifiedCount: 0,
        isMetadataFallback: Boolean(sp.is_metadata_fallback),
      };
      if (!existing) byName.set(sp.name, cur);
      if (isMod) {
        cur.modifiedCount += sp.line_count;
        if (existing && sp.line_count > 0) cur.isMetadataFallback = false;
      } else {
        cur.addedCount += sp.line_count;
        if (existing) cur.isMetadataFallback &&= Boolean(sp.is_metadata_fallback);
      }
    }
  };
  addList(entry.added_speakers, false);
  addList(entry.modified_speakers, true);
  return [...byName.entries()]
    .map(([name, c]) => ({
      name,
      addedCount: c.addedCount,
      modifiedCount: c.modifiedCount,
      isMetadataFallback: !c.addedCount && !c.modifiedCount && c.isMetadataFallback,
    }))
    .toSorted(
      (a, b) =>
        Number(a.isMetadataFallback) - Number(b.isMetadataFallback) ||
        b.addedCount + b.modifiedCount - (a.addedCount + a.modifiedCount) ||
        b.addedCount - a.addedCount ||
        (a.name < b.name ? -1 : a.name > b.name ? 1 : 0),
    );
}

export const resolvePoolSpeakerChangelogFilter = (
  addedCount: number,
  modifiedCount: number,
): "added" | "modified" | "all" =>
  addedCount > 0 && !modifiedCount
    ? "added"
    : modifiedCount > 0 && !addedCount
      ? "modified"
      : "all";

export function scrollElementIntoViewAsync(
  element: Element,
  options: ScrollIntoViewOptions = { behavior: "smooth", block: "center" },
): Promise<void> {
  const res: unknown = element.scrollIntoView(options);
  if (res instanceof Promise) return res.then(() => undefined);
  if (typeof window === "undefined") return Promise.resolve();
  return new Promise<void>((resolve) => {
    const ac = new AbortController();
    let timerId: ReturnType<typeof setTimeout> | null = null;
    const finish = () => {
      if (timerId !== null) clearTimeout(timerId);
      ac.abort();
      resolve();
    };
    const arm = () => {
      if (timerId !== null) clearTimeout(timerId);
      timerId = setTimeout(finish, 100);
    };
    window.addEventListener("scrollend", finish, { once: true, signal: ac.signal });
    window.addEventListener("scroll", arm, { passive: true, signal: ac.signal });
    arm();
  });
}
