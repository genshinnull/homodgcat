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

type BoundedContent = QuestCollectionContent | FlatCollectionContent;
type LineChangeKind = "added" | "modified" | null;

export interface ExitSinkHint {
  readonly targetNodeId: number;
  readonly text: string;
  readonly secondaryText: string | null;
}

interface PreparedConversationLine {
  readonly line: DialogueLineView;
  readonly isPairedExit: boolean;
  readonly displayDepth: number;
  readonly exitHints: readonly ExitSinkHint[];
}

export interface PlayscriptGroup {
  readonly id: string;
  readonly isChoice: boolean;
  readonly isPairedExit: boolean;
  readonly branchDepth: number;
  readonly speakerName: string | null;
  readonly overrideSpeakerName: string | null;
  readonly titleSpeakerName: string | null;
  readonly secondarySpeakerName: string | null;
  readonly secondaryOverrideSpeakerName: string | null;
  readonly secondaryTitleSpeakerName: string | null;
  readonly lines: readonly DialogueLineView[];
  readonly exitHints: readonly ExitSinkHint[];
}

export interface FlatScriptLine {
  readonly globalIndex: number;
  readonly convKey: string;
  readonly nodeId: number;
  readonly line: DialogueLineView;
  readonly subquestId: number | null;
  readonly subquestLabel: string | null;
  readonly isUnattached: boolean;
  readonly changeKind: LineChangeKind;
}

export interface CoalescedSubquestStep {
  readonly subquestId: number;
  readonly subquestIds: readonly number[];
  readonly subOrder: number;
  readonly label: string;
  readonly secondaryLabel: string | null;
  readonly hasContent: boolean;
  readonly conversations: readonly ConversationView[];
  readonly subtitles: readonly SubtitleView[];
  readonly redactedTalks: readonly RedactedTalkView[];
}

export interface SubquestOutlineItem {
  readonly subquestId: number;
  readonly subOrder: number;
  readonly label: string;
  readonly secondaryLabel: string | null;
  readonly lineCount: number;
  readonly subtitleCount: number;
  readonly redactedLineCount: number;
  readonly hasDialogue: boolean;
  readonly firstLineIndex: number | null;
  readonly fraction: number;
}

export interface UnattachedOutlineSummary {
  readonly convCount: number;
  readonly lineCount: number;
  readonly subtitleCount: number;
  readonly redactedTalkCount: number;
  readonly redactedLineCount: number;
}

interface ChangedSubtitleRef {
  readonly domId: string;
  readonly subquestId: number | null;
  readonly changeKind: "added" | "modified";
}

interface FlattenedBoundedScript {
  readonly steps: readonly CoalescedSubquestStep[];
  readonly subquestIdToAnchorId: ReadonlyMap<number, number>;
  readonly lines: readonly FlatScriptLine[];
  readonly duplicateNodeIds: ReadonlySet<number>;
  readonly outline: readonly SubquestOutlineItem[];
  readonly unattachedSummary: UnattachedOutlineSummary | null;
  readonly changedLineIndices: readonly number[];
  readonly changedSubtitles: readonly ChangedSubtitleRef[];
  readonly addedCount: number;
  readonly modifiedCount: number;
  readonly speakerLineIndices: ReadonlyMap<string, readonly number[]>;
}

interface MinimapBand {
  readonly startFrac: number;
  readonly endFrac: number;
  readonly color: string;
  readonly isMuted: boolean;
  readonly speakerName: string | null;
}

interface MinimapChangeTick {
  readonly posFrac: number;
  readonly kind: "added" | "modified";
  readonly convKey: string;
  readonly nodeId: number;
  readonly visibleIndex: number;
}

interface MinimapDivider {
  readonly posFrac: number;
  readonly label: string;
  readonly subquestId: number;
}

export interface MinimapModel {
  readonly totalVisibleLines: number;
  readonly bands: readonly MinimapBand[];
  readonly changeTicks: readonly MinimapChangeTick[];
  readonly dividers: readonly MinimapDivider[];
  readonly unattachedStartFrac: number | null;
}

interface ChangelogChapterGroup {
  readonly chapterId: number;
  readonly chapterNum: string | null;
  readonly chapterTitle: string | null;
  readonly questFamily: DialogueChangelogEntry["collection"]["quest_family"];
  readonly entries: readonly DialogueChangelogEntry[];
  readonly totalNewLines: number;
  readonly totalModifiedLines: number;
  readonly totalRedactedLines: number;
}

interface ChangelogTagGroup {
  readonly tag: string;
  readonly entries: readonly DialogueChangelogEntry[];
  readonly totalNewLines: number;
  readonly totalModifiedLines: number;
  readonly totalRedactedLines: number;
}

interface GroupedDialogueChangelog {
  readonly updatedBounded: readonly DialogueChangelogEntry[];
  readonly newChapterGroups: readonly ChangelogChapterGroup[];
  readonly newTagGroups: readonly ChangelogTagGroup[];
  readonly newStandalone: readonly DialogueChangelogEntry[];
  readonly unboundedPools: readonly DialogueChangelogEntry[];
}

const SPEAKER_PALETTE: readonly string[] = [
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
];

export const NEUTRAL_MINIMAP_BAND_COLOR = "var(--border)";

export function resolveLineChangeKind(line: DialogueLineView): LineChangeKind {
  const primary = line.change?.kind ?? null;
  const secondary = line.secondary?.change?.kind ?? null;
  if (primary === "modified" || secondary === "modified") {
    return "modified";
  }
  if (primary === "added" || secondary === "added") {
    return "added";
  }
  return null;
}

export function resolveSubtitleChangeKind(subtitle: SubtitleView): LineChangeKind {
  const primary = subtitle.change?.kind ?? null;
  const secondary = subtitle.secondary?.change?.kind ?? null;
  if (primary === "modified" || secondary === "modified") {
    return "modified";
  }
  if (primary === "added" || secondary === "added") {
    return "added";
  }
  return null;
}

function sameSpeakerTuple(
  a: DialogueLineView,
  b: DialogueLineView,
  hasSecondary: boolean,
): boolean {
  if (
    (a.speaker_name ?? null) !== (b.speaker_name ?? null) ||
    (a.override_speaker_name ?? null) !== (b.override_speaker_name ?? null) ||
    (a.title_speaker_name ?? null) !== (b.title_speaker_name ?? null)
  ) {
    return false;
  }
  if (!hasSecondary) {
    return true;
  }
  return (
    (a.secondary?.speaker_name ?? null) === (b.secondary?.speaker_name ?? null) &&
    (a.secondary?.override_speaker_name ?? null) === (b.secondary?.override_speaker_name ?? null) &&
    (a.secondary?.title_speaker_name ?? null) === (b.secondary?.title_speaker_name ?? null)
  );
}

export function prepareConversationLines(
  lines: readonly DialogueLineView[],
): PreparedConversationLine[] {
  const n = lines.length;
  if (n === 0) {
    return [];
  }
  const idxByNode = new Map<number, number>();
  for (let i = 0; i < n; i += 1) {
    const nid = lines[i]!.dialog_node_id;
    if (!idxByNode.has(nid)) {
      idxByNode.set(nid, i);
    }
  }
  const fwdChildren: number[][] = Array.from({ length: n }, () => []);
  const fwdParents: number[][] = Array.from({ length: n }, () => []);
  for (let i = 0; i < n; i += 1) {
    const nextIds = lines[i]!.next_dialog_ids ?? [];
    const seen = new Set<number>();
    for (const targetId of nextIds) {
      const targetIdx = idxByNode.get(targetId);
      if (targetIdx !== undefined && targetIdx > i && !seen.has(targetIdx)) {
        seen.add(targetIdx);
        fwdChildren[i]!.push(targetIdx);
        fwdParents[targetIdx]!.push(i);
      }
    }
  }
  const isExitSink: boolean[] = lines.map(
    (line, idx) =>
      Boolean(line.is_choice) &&
      fwdChildren[idx]!.length === 0 &&
      (line.back_edge_ids?.length ?? 0) === 0,
  );
  const hoistedIndices = new Set<number>();
  const pairedExitsAfter = new Map<number, number[]>();
  const exitHintsByIndex = new Map<number, ExitSinkHint[]>();

  for (let u = 0; u < n; u += 1) {
    const children = fwdChildren[u]!;
    if (children.length <= 1) {
      continue;
    }
    const nonSinks: number[] = [];
    const sinks: number[] = [];
    for (const childIdx of children) {
      if (isExitSink[childIdx]) {
        sinks.push(childIdx);
      } else {
        nonSinks.push(childIdx);
      }
    }
    if (nonSinks.length !== 1 || sinks.length === 0) {
      continue;
    }
    const contIdx = nonSinks[0]!;
    const canPairInline = Boolean(lines[contIdx]!.is_choice);
    for (const sinkIdx of sinks) {
      if (canPairInline && fwdParents[sinkIdx]!.length === 1) {
        hoistedIndices.add(sinkIdx);
        const list = pairedExitsAfter.get(contIdx);
        if (list !== undefined) {
          list.push(sinkIdx);
        } else {
          pairedExitsAfter.set(contIdx, [sinkIdx]);
        }
      } else if (fwdParents[sinkIdx]!.length > 1) {
        const sinkLine = lines[sinkIdx]!;
        const hint: ExitSinkHint = {
          targetNodeId: sinkLine.dialog_node_id,
          text: sinkLine.text ?? "",
          secondaryText: sinkLine.secondary?.text ?? null,
        };
        const hints = exitHintsByIndex.get(contIdx);
        if (hints !== undefined) {
          if (!hints.some((existing) => existing.targetNodeId === hint.targetNodeId)) {
            hints.push(hint);
          }
        } else {
          exitHintsByIndex.set(contIdx, [hint]);
        }
      }
    }
  }

  const out: PreparedConversationLine[] = [];
  for (let i = 0; i < n; i += 1) {
    if (hoistedIndices.has(i)) {
      continue;
    }
    const line = lines[i]!;
    const depth = line.branch_depth ?? 0;
    out.push({
      line,
      isPairedExit: false,
      displayDepth: depth,
      exitHints: exitHintsByIndex.get(i) ?? [],
    });
    const paired = pairedExitsAfter.get(i);
    if (paired !== undefined) {
      for (const exitIdx of paired) {
        out.push({
          line: lines[exitIdx]!,
          isPairedExit: true,
          displayDepth: depth,
          exitHints: [],
        });
      }
    }
  }
  return out;
}

export function groupConversationLines(
  lines: readonly DialogueLineView[],
  hasSecondary: boolean,
): PlayscriptGroup[] {
  const prepared = prepareConversationLines(lines);
  const groups: PlayscriptGroup[] = [];
  for (let i = 0; i < prepared.length; i += 1) {
    const item = prepared[i]!;
    const { line } = item;
    const prevGroup = groups.at(-1);
    const prevLine = prevGroup?.lines.at(-1);
    const canMerge =
      prevGroup !== undefined &&
      prevLine !== undefined &&
      !prevLine.is_choice &&
      !line.is_choice &&
      !prevGroup.isPairedExit &&
      !item.isPairedExit &&
      prevGroup.exitHints.length === 0 &&
      item.exitHints.length === 0 &&
      (prevLine.back_edge_ids?.length ?? 0) === 0 &&
      prevGroup.branchDepth === item.displayDepth &&
      sameSpeakerTuple(prevLine, line, hasSecondary);

    if (canMerge) {
      groups[groups.length - 1] = {
        ...prevGroup,
        lines: [...prevGroup.lines, line],
      };
    } else {
      groups.push({
        id: `${line.conversation_key}#${line.dialog_node_id}#${i}`,
        isChoice: Boolean(line.is_choice),
        isPairedExit: item.isPairedExit,
        branchDepth: item.displayDepth,
        speakerName: line.speaker_name ?? null,
        overrideSpeakerName: line.override_speaker_name ?? null,
        titleSpeakerName: line.title_speaker_name ?? null,
        secondarySpeakerName: line.secondary?.speaker_name ?? null,
        secondaryOverrideSpeakerName: line.secondary?.override_speaker_name ?? null,
        secondaryTitleSpeakerName: line.secondary?.title_speaker_name ?? null,
        lines: [line],
        exitHints: item.exitHints,
      });
    }
  }
  return groups;
}

function getSubquestRawLabel(desc: string | undefined, stepDesc: string | undefined): string {
  const cleanedDesc = (desc ?? "").trim();
  if (cleanedDesc.length > 0) {
    return cleanedDesc;
  }
  return (stepDesc ?? "").trim();
}

function hasSubquestContent(sq: SubquestView): boolean {
  return (
    (sq.conversations?.length ?? 0) > 0 ||
    (sq.subtitles?.length ?? 0) > 0 ||
    (sq.redacted_talks?.length ?? 0) > 0
  );
}

interface PreparedSubquest {
  readonly sq: SubquestView;
  readonly primaryRaw: string;
  readonly secondaryRaw: string | null;
  readonly hasContent: boolean;
}

export function coalesceQuestSubquests(
  subquests: readonly SubquestView[],
  hasSecondary: boolean,
): CoalescedSubquestStep[] {
  const visible: PreparedSubquest[] = [];
  for (const sq of subquests) {
    const primaryRaw = getSubquestRawLabel(sq.desc, sq.step_desc);
    const hasContent = hasSubquestContent(sq);
    if (primaryRaw.length === 0 && !hasContent) {
      continue;
    }
    const secRaw =
      hasSecondary && sq.secondary
        ? getSubquestRawLabel(sq.secondary.desc, sq.secondary.step_desc)
        : "";
    visible.push({
      sq,
      primaryRaw,
      secondaryRaw: secRaw.length > 0 ? secRaw : null,
      hasContent,
    });
  }

  const steps: CoalescedSubquestStep[] = [];
  let i = 0;
  while (i < visible.length) {
    const first = visible[i]!;
    if (first.primaryRaw.length === 0) {
      steps.push({
        subquestId: first.sq.subquest_id,
        subquestIds: [first.sq.subquest_id],
        subOrder: first.sq.sub_order,
        label: `#${first.sq.sub_order}`,
        secondaryLabel: first.secondaryRaw,
        hasContent: true,
        conversations: first.sq.conversations ?? [],
        subtitles: first.sq.subtitles ?? [],
        redactedTalks: first.sq.redacted_talks ?? [],
      });
      i += 1;
      continue;
    }

    let j = i + 1;
    while (
      j < visible.length &&
      visible[j]!.primaryRaw === first.primaryRaw &&
      (!hasSecondary || visible[j]!.secondaryRaw === first.secondaryRaw)
    ) {
      j += 1;
    }

    const run = visible.slice(i, j);
    const contentIndices: number[] = [];
    for (let k = 0; k < run.length; k += 1) {
      if (run[k]!.hasContent) {
        contentIndices.push(k);
      }
    }

    if (contentIndices.length === 0) {
      steps.push({
        subquestId: run[0]!.sq.subquest_id,
        subquestIds: run.map((item) => item.sq.subquest_id),
        subOrder: run[0]!.sq.sub_order,
        label: first.primaryRaw,
        secondaryLabel: first.secondaryRaw,
        hasContent: false,
        conversations: [],
        subtitles: [],
        redactedTalks: [],
      });
    } else {
      for (let pos = 0; pos < contentIndices.length; pos += 1) {
        const contentIdx = contentIndices[pos]!;
        const start = pos === 0 ? 0 : contentIndices[pos - 1]! + 1;
        const end = pos === contentIndices.length - 1 ? run.length : contentIdx + 1;
        const owner = run[contentIdx]!.sq;
        steps.push({
          subquestId: owner.subquest_id,
          subquestIds: run.slice(start, end).map((item) => item.sq.subquest_id),
          subOrder: owner.sub_order,
          label: first.primaryRaw,
          secondaryLabel: first.secondaryRaw,
          hasContent: true,
          conversations: owner.conversations ?? [],
          subtitles: owner.subtitles ?? [],
          redactedTalks: owner.redacted_talks ?? [],
        });
      }
    }
    i = j;
  }

  return steps;
}

export function findDuplicateConversationNodeIds(
  conversations: readonly ConversationView[],
): ReadonlySet<number> {
  const counts = new Map<number, number>();
  for (const conv of conversations) {
    for (const line of conv.lines ?? []) {
      counts.set(line.dialog_node_id, (counts.get(line.dialog_node_id) ?? 0) + 1);
    }
  }
  const dupes = new Set<number>();
  for (const [nodeId, count] of counts) {
    if (count > 1) {
      dupes.add(nodeId);
    }
  }
  return dupes;
}

export function flattenBoundedScript(content: BoundedContent): FlattenedBoundedScript {
  const flatLines: FlatScriptLine[] = [];
  const nodeCounts = new Map<number, number>();
  const outline: SubquestOutlineItem[] = [];
  const changedLineIndices: number[] = [];
  const changedSubtitles: ChangedSubtitleRef[] = [];
  const speakerIndices = new Map<string, number[]>();
  const subquestIdToAnchorId = new Map<number, number>();
  let steps: readonly CoalescedSubquestStep[] = [];
  let unattachedSummary: UnattachedOutlineSummary | null = null;
  let addedCount = 0;
  let modifiedCount = 0;

  const recordSubtitleChanges = (
    subtitles: readonly SubtitleView[] | undefined,
    subquestId: number | null,
  ): void => {
    for (const sub of subtitles ?? []) {
      const changeKind = resolveSubtitleChangeKind(sub);
      if (changeKind === null) {
        continue;
      }
      changedSubtitles.push({
        domId: `subtitle-${sub.cutscene_id}-${sub.text_key}`,
        subquestId,
        changeKind,
      });
      if (changeKind === "added") {
        addedCount += 1;
      } else {
        modifiedCount += 1;
      }
    }
  };

  const pushConversation = (
    conv: ConversationView,
    subquestId: number | null,
    subquestLabel: string | null,
    isUnattached: boolean,
  ): void => {
    for (const { line } of prepareConversationLines(conv.lines ?? [])) {
      const idx = flatLines.length;
      const changeKind = resolveLineChangeKind(line);
      if (changeKind !== null) {
        changedLineIndices.push(idx);
        if (changeKind === "added") {
          addedCount += 1;
        } else {
          modifiedCount += 1;
        }
      }
      nodeCounts.set(line.dialog_node_id, (nodeCounts.get(line.dialog_node_id) ?? 0) + 1);
      if (line.speaker_name) {
        const list = speakerIndices.get(line.speaker_name);
        if (list !== undefined) {
          list.push(idx);
        } else {
          speakerIndices.set(line.speaker_name, [idx]);
        }
      }
      flatLines.push({
        globalIndex: idx,
        convKey: conv.conversation_key,
        nodeId: line.dialog_node_id,
        line,
        subquestId,
        subquestLabel,
        isUnattached,
        changeKind,
      });
    }
  };

  if (content.content_kind === "quest") {
    const hasSecondary =
      content.secondary_locale !== null && content.secondary_locale !== undefined;
    steps = coalesceQuestSubquests(content.subquests ?? [], hasSecondary);
    const rawOutline: Array<{
      subquestId: number;
      subOrder: number;
      label: string;
      secondaryLabel: string | null;
      lineCount: number;
      subtitleCount: number;
      redactedLineCount: number;
      firstLineIndex: number | null;
    }> = [];
    for (const step of steps) {
      for (const memberId of step.subquestIds) {
        subquestIdToAnchorId.set(memberId, step.subquestId);
      }
      const startIndex = flatLines.length;
      for (const conv of step.conversations) {
        pushConversation(conv, step.subquestId, step.label, false);
      }
      recordSubtitleChanges(step.subtitles, step.subquestId);
      const lineCount = flatLines.length - startIndex;
      const subtitleCount = step.subtitles.length;
      const redactedLineCount = step.redactedTalks.reduce(
        (acc, talk) => acc + (talk.line_count ?? talk.lines?.length ?? 0),
        0,
      );
      rawOutline.push({
        subquestId: step.subquestId,
        subOrder: step.subOrder,
        label: step.label,
        secondaryLabel: step.secondaryLabel,
        lineCount,
        subtitleCount,
        redactedLineCount,
        firstLineIndex: lineCount > 0 ? startIndex : null,
      });
    }
    const unattachedConvs = content.unattached_conversations ?? [];
    const unattachedStartIndex = flatLines.length;
    for (const conv of unattachedConvs) {
      pushConversation(conv, null, null, true);
    }
    const unattachedLineCount = flatLines.length - unattachedStartIndex;
    const unattachedSubtitleCount = content.unattached_subtitles?.length ?? 0;
    const unattachedRedactedTalks = content.unattached_redacted_talks ?? [];
    const unattachedRedactedLineCount = unattachedRedactedTalks.reduce(
      (acc, talk) => acc + (talk.line_count ?? talk.lines?.length ?? 0),
      0,
    );
    if (
      unattachedConvs.length > 0 ||
      unattachedSubtitleCount > 0 ||
      unattachedRedactedTalks.length > 0
    ) {
      unattachedSummary = {
        convCount: unattachedConvs.length,
        lineCount: unattachedLineCount,
        subtitleCount: unattachedSubtitleCount,
        redactedTalkCount: unattachedRedactedTalks.length,
        redactedLineCount: unattachedRedactedLineCount,
      };
    }
    recordSubtitleChanges(content.unattached_subtitles, null);
    const total = Math.max(1, flatLines.length);
    for (const item of rawOutline) {
      outline.push({
        ...item,
        hasDialogue: item.lineCount > 0 || item.subtitleCount > 0 || item.redactedLineCount > 0,
        fraction: item.firstLineIndex !== null ? item.firstLineIndex / total : 0,
      });
    }
  } else {
    for (const conv of content.conversations ?? []) {
      pushConversation(conv, null, null, false);
    }
  }

  const duplicateNodeIds = new Set<number>();
  for (const [nodeId, count] of nodeCounts) {
    if (count > 1) {
      duplicateNodeIds.add(nodeId);
    }
  }

  return {
    steps,
    subquestIdToAnchorId,
    lines: flatLines,
    duplicateNodeIds,
    outline,
    unattachedSummary,
    changedLineIndices,
    changedSubtitles,
    addedCount,
    modifiedCount,
    speakerLineIndices: speakerIndices,
  };
}

export function assignSpeakerColors(
  speakers: readonly CollectionSpeakerBreakdown[],
  selectedSpeakers: readonly string[],
  hoveredSpeaker: string | null = null,
): ReadonlyMap<string, string> {
  const colorMap = new Map<string, string>();
  const realSpeakers = speakers.filter((sp) => !sp.is_metadata_fallback);
  const topCount = Math.min(realSpeakers.length, SPEAKER_PALETTE.length);
  for (let i = 0; i < topCount; i += 1) {
    const speaker = realSpeakers[i]!;
    colorMap.set(speaker.name, SPEAKER_PALETTE[i]!);
  }
  const activeColors = new Set<string>();
  for (const name of selectedSpeakers) {
    const existing = colorMap.get(name);
    if (existing !== undefined) {
      activeColors.add(existing);
    }
  }
  let overflowIdx = 0;
  const pickDynamicColor = (): string => {
    for (let step = 0; step < SPEAKER_PALETTE.length; step += 1) {
      const candidate = SPEAKER_PALETTE[(overflowIdx + step) % SPEAKER_PALETTE.length]!;
      if (!activeColors.has(candidate)) {
        overflowIdx = (overflowIdx + step + 1) % SPEAKER_PALETTE.length;
        activeColors.add(candidate);
        return candidate;
      }
    }
    const fallback = SPEAKER_PALETTE[overflowIdx % SPEAKER_PALETTE.length]!;
    overflowIdx = (overflowIdx + 1) % SPEAKER_PALETTE.length;
    return fallback;
  };
  for (const name of selectedSpeakers) {
    if (!colorMap.has(name)) {
      colorMap.set(name, pickDynamicColor());
    }
  }
  if (hoveredSpeaker !== null && !colorMap.has(hoveredSpeaker)) {
    colorMap.set(hoveredSpeaker, pickDynamicColor());
  }
  return colorMap;
}

export function buildSpeakerSparklines(
  totalLines: number,
  speakerLineIndices: ReadonlyMap<string, readonly number[]>,
  binCount = 28,
): ReadonlyMap<string, readonly number[]> {
  const result = new Map<string, readonly number[]>();
  if (totalLines <= 0 || binCount <= 0) {
    return result;
  }
  for (const [speaker, indices] of speakerLineIndices) {
    const counts = new Array<number>(binCount).fill(0);
    let maxCount = 0;
    for (const idx of indices) {
      const bin = Math.min(binCount - 1, Math.floor((idx / totalLines) * binCount));
      const next = (counts[bin] ?? 0) + 1;
      counts[bin] = next;
      if (next > maxCount) {
        maxCount = next;
      }
    }
    const normalized = counts.map((c) => (c === 0 ? 0 : Math.max(0.24, c / Math.max(1, maxCount))));
    result.set(speaker, normalized);
  }
  return result;
}

export function buildMinimapModel(
  visibleLines: readonly FlatScriptLine[],
  speakerColors: ReadonlyMap<string, string>,
  selectedSpeakers: ReadonlySet<string>,
  hoveredSpeaker: string | null,
  showChangeTicks: boolean,
): MinimapModel {
  const total = visibleLines.length;
  if (total === 0) {
    return {
      totalVisibleLines: 0,
      bands: [],
      changeTicks: [],
      dividers: [],
      unattachedStartFrac: null,
    };
  }

  const focusSpeakers = new Set<string>(selectedSpeakers);
  if (hoveredSpeaker !== null) {
    focusSpeakers.add(hoveredSpeaker);
  }
  const hasFocus = focusSpeakers.size > 0;

  const slotCount = Math.min(total, 140);
  const rawBands: MinimapBand[] = [];
  for (let slot = 0; slot < slotCount; slot += 1) {
    const startIdx = Math.floor((slot / slotCount) * total);
    const endIdx = Math.max(startIdx + 1, Math.floor(((slot + 1) / slotCount) * total));
    const speakerCounts = new Map<string, number>();
    let focusedSpeaker: string | null = null;
    let focusedBest = 0;
    for (let i = startIdx; i < endIdx; i += 1) {
      const sp = visibleLines[i]?.line.speaker_name ?? null;
      if (!sp) {
        continue;
      }
      const nextCount = (speakerCounts.get(sp) ?? 0) + 1;
      speakerCounts.set(sp, nextCount);
      if (hasFocus && focusSpeakers.has(sp) && nextCount > focusedBest) {
        focusedBest = nextCount;
        focusedSpeaker = sp;
      }
    }

    let chosenSpeaker: string | null = focusedSpeaker;
    if (chosenSpeaker === null && !hasFocus) {
      let bestCount = 0;
      for (const [sp, cnt] of speakerCounts) {
        if (cnt > bestCount) {
          bestCount = cnt;
          chosenSpeaker = sp;
        }
      }
    }

    const isMuted = hasFocus && chosenSpeaker === null;
    const assignedColor =
      chosenSpeaker !== null ? (speakerColors.get(chosenSpeaker) ?? null) : null;
    const color =
      chosenSpeaker === null
        ? NEUTRAL_MINIMAP_BAND_COLOR
        : assignedColor !== null
          ? assignedColor
          : hasFocus
            ? "var(--primary)"
            : NEUTRAL_MINIMAP_BAND_COLOR;
    const startFrac = slot / slotCount;
    const endFrac = (slot + 1) / slotCount;

    const prev = rawBands.at(-1);
    if (
      prev &&
      prev.color === color &&
      prev.isMuted === isMuted &&
      prev.speakerName === chosenSpeaker
    ) {
      rawBands[rawBands.length - 1] = { ...prev, endFrac };
    } else {
      rawBands.push({ startFrac, endFrac, color, isMuted, speakerName: chosenSpeaker });
    }
  }

  const changeTicks: MinimapChangeTick[] = [];
  if (showChangeTicks) {
    for (let i = 0; i < total; i += 1) {
      const item = visibleLines[i]!;
      if (item.changeKind !== null) {
        changeTicks.push({
          posFrac: (i + 0.5) / total,
          kind: item.changeKind,
          convKey: item.convKey,
          nodeId: item.nodeId,
          visibleIndex: i,
        });
      }
    }
  }

  const dividers: MinimapDivider[] = [];
  let prevSubquestId: number | null = null;
  let firstUnattachedIdx: number | null = null;
  for (let i = 0; i < total; i += 1) {
    const item = visibleLines[i]!;
    if (firstUnattachedIdx === null && item.isUnattached) {
      firstUnattachedIdx = i;
    }
    if (item.subquestId !== null && item.subquestId !== prevSubquestId) {
      if (i > 0) {
        dividers.push({
          posFrac: i / total,
          label: item.subquestLabel ?? `#${item.subquestId}`,
          subquestId: item.subquestId,
        });
      }
      prevSubquestId = item.subquestId;
    }
  }

  return {
    totalVisibleLines: total,
    bands: rawBands,
    changeTicks,
    dividers,
    unattachedStartFrac: firstUnattachedIdx !== null ? firstUnattachedIdx / total : null,
  };
}

export function groupChangelogEntries(
  entries: readonly DialogueChangelogEntry[],
): GroupedDialogueChangelog {
  const updatedBounded: DialogueChangelogEntry[] = [];
  const unboundedPools: DialogueChangelogEntry[] = [];
  const newStandalone: DialogueChangelogEntry[] = [];
  const chapterOrder: number[] = [];
  const byChapter = new Map<number, DialogueChangelogEntry[]>();
  const byTag = new Map<string, DialogueChangelogEntry[]>();

  for (const entry of entries) {
    if (!entry.is_bounded) {
      unboundedPools.push(entry);
      continue;
    }
    if (!entry.is_new_collection) {
      updatedBounded.push(entry);
      continue;
    }
    const chapterId = entry.collection.chapter_id ?? null;
    const questTag = entry.collection.quest_tag ?? null;
    if (chapterId !== null) {
      const bucket = byChapter.get(chapterId);
      if (bucket !== undefined) {
        bucket.push(entry);
      } else {
        chapterOrder.push(chapterId);
        byChapter.set(chapterId, [entry]);
      }
    } else if (questTag) {
      const bucket = byTag.get(questTag);
      if (bucket !== undefined) {
        bucket.push(entry);
      } else {
        byTag.set(questTag, [entry]);
      }
    } else {
      newStandalone.push(entry);
    }
  }

  const newChapterGroups: ChangelogChapterGroup[] = chapterOrder.map((chapterId) => {
    const list = byChapter.get(chapterId) ?? [];
    const first = list[0]!;
    let totalNewLines = 0;
    let totalModifiedLines = 0;
    let totalRedactedLines = 0;
    for (const item of list) {
      totalNewLines += item.new_line_count;
      totalModifiedLines += item.modified_line_count;
      totalRedactedLines += item.redacted_line_count ?? 0;
    }
    return {
      chapterId,
      chapterNum: first.collection.chapter_num ?? null,
      chapterTitle: first.collection.chapter_title ?? null,
      questFamily: first.collection.quest_family ?? null,
      entries: list,
      totalNewLines,
      totalModifiedLines,
      totalRedactedLines,
    };
  });

  const newTagGroups: ChangelogTagGroup[] = Array.from(byTag.entries())
    .map(([tag, list]) => {
      let totalNewLines = 0;
      let totalModifiedLines = 0;
      let totalRedactedLines = 0;
      for (const item of list) {
        totalNewLines += item.new_line_count;
        totalModifiedLines += item.modified_line_count;
        totalRedactedLines += item.redacted_line_count ?? 0;
      }
      return {
        tag,
        entries: list,
        totalNewLines,
        totalModifiedLines,
        totalRedactedLines,
      };
    })
    .sort((a, b) => b.entries.length - a.entries.length || a.tag.localeCompare(b.tag));

  return {
    updatedBounded,
    newChapterGroups,
    newTagGroups,
    newStandalone,
    unboundedPools,
  };
}

export function matchesSpeakerQuery(
  speaker: Pick<CollectionSpeakerBreakdown, "name" | "override_variants" | "title_variants">,
  rawQuery: string,
): boolean {
  const q = rawQuery.trim().toLowerCase();
  if (q.length === 0) {
    return true;
  }
  if (speaker.name.toLowerCase().includes(q)) {
    return true;
  }
  for (const v of speaker.override_variants ?? []) {
    if (v.name.toLowerCase().includes(q)) {
      return true;
    }
  }
  for (const v of speaker.title_variants ?? []) {
    if (v.name.toLowerCase().includes(q)) {
      return true;
    }
  }
  return false;
}

const VOICE_TAKE_SUFFIX_RE = /^(?:\d+[a-z]?|[a-z])$/i;

export const DEFAULT_REDACTED_AUTO_EXPAND_LIMIT = 3;

function extractVoiceStemToken(stem: string): string {
  const tokens = stem.split("_").filter((tok) => tok.length > 0);
  if (tokens.length === 0) {
    return "";
  }
  let idx = tokens.length - 1;
  while (idx > 0 && VOICE_TAKE_SUFFIX_RE.test(tokens[idx]!)) {
    idx -= 1;
  }
  if (idx > 0 && tokens[idx]!.toLowerCase() === "modal") {
    idx -= 1;
  }
  return tokens[idx]!;
}

export function parseVoiceCueToken(sourceFile: string): readonly [string, string] {
  const parts = sourceFile
    .replaceAll("/", "\\")
    .split("\\")
    .filter((part) => part.length > 0);
  if (parts.length === 0) {
    return ["", ""];
  }
  const filename = parts[parts.length - 1]!;
  const stem = filename.toLowerCase().endsWith(".wem") ? filename.slice(0, -4) : filename;
  if (parts.length === 1) {
    return ["", extractVoiceStemToken(stem)];
  }
  if (parts.length === 2) {
    const voiceDir = parts[0]!;
    const tokens = stem.split("_").filter((tok) => tok.length > 0);
    if (tokens.length >= 2 && tokens[0]!.toLowerCase() === "vo") {
      return [voiceDir, tokens[1]!];
    }
    return [voiceDir, stem];
  }
  const parent = parts[parts.length - 2]!;
  const parentLower = parent.toLowerCase();
  if (parentLower === "vo_npc") {
    return [parent, extractVoiceStemToken(stem)];
  }
  if (parentLower.startsWith("npc_")) {
    const grandParent = parts[parts.length - 3]!;
    const voiceDir = grandParent.toLowerCase() === "vo_npc" ? grandParent : parent;
    return [voiceDir, extractVoiceStemToken(stem)];
  }
  if (parentLower === "vo_cs") {
    return [parent, extractVoiceStemToken(stem)];
  }
  if (parentLower.startsWith("vo_") && parent.length > 3) {
    return [parent, parent.slice(3)];
  }
  return [parent, extractVoiceStemToken(stem)];
}

export function redactedTalkMatchesVoiceCue(
  talk: Pick<RedactedTalkView, "lines">,
  cue: Pick<RedactedVoiceCueView, "voice_dir" | "voice_token">,
): boolean {
  for (const line of talk.lines ?? []) {
    for (const voice of line.voices ?? []) {
      const [dir, token] = parseVoiceCueToken(voice.source_file);
      if (dir === cue.voice_dir && token === cue.voice_token) {
        return true;
      }
    }
  }
  return false;
}

export function formatVoiceCueLabel(
  cue: Pick<RedactedVoiceCueView, "voice_dir" | "voice_token">,
): string {
  const dir = cue.voice_dir.trim();
  const token = cue.voice_token.trim();
  if (dir.length === 0) {
    return token;
  }
  if (token.length === 0) {
    return dir;
  }
  const dirLower = dir.toLowerCase();
  const tokenLower = token.toLowerCase();
  if (dirLower === `vo_${tokenLower}` || dirLower === tokenLower) {
    return dir;
  }
  return `${dir}/${token}`;
}

export function shouldAutoExpandRedactedTalk(
  talk: Pick<RedactedTalkView, "voiced_line_count" | "has_unredacted_speakers">,
): boolean {
  return (talk.voiced_line_count ?? 0) > 0 || Boolean(talk.has_unredacted_speakers);
}

export function shouldInitiallyExpandRedactedTalk(
  talk: Pick<RedactedTalkView, "voiced_line_count" | "has_unredacted_speakers">,
  totalTalkCount: number,
  maxAutoExpandCount = DEFAULT_REDACTED_AUTO_EXPAND_LIMIT,
): boolean {
  return totalTalkCount <= maxAutoExpandCount && shouldAutoExpandRedactedTalk(talk);
}

function voiceGenderRank(gender: number | undefined): number {
  if (gender === 2) {
    return 0;
  }
  if (gender === 1) {
    return 1;
  }
  return 2;
}

export function orderVoiceRefs(
  voices: readonly DialogueVoiceRefView[] | undefined,
): readonly DialogueVoiceRefView[] {
  if (!voices || voices.length <= 1) {
    return voices ?? [];
  }
  return voices.toSorted((a, b) => voiceGenderRank(a.gender) - voiceGenderRank(b.gender));
}

export function splitVoicePath(sourceFile: string): {
  readonly dir: string;
  readonly filename: string;
} {
  const lastBackslash = sourceFile.lastIndexOf("\\");
  const lastSlash = sourceFile.lastIndexOf("/");
  const sepIdx = Math.max(lastBackslash, lastSlash);
  if (sepIdx < 0) {
    return { dir: "", filename: sourceFile };
  }
  return {
    dir: sourceFile.slice(0, sepIdx + 1),
    filename: sourceFile.slice(sepIdx + 1),
  };
}

export function computeSpeakerVoicedBarPercents(
  newLineCount: number,
  newVoicedLineCount: number,
  maxSpeakerNewLines: number,
): { readonly totalPct: number; readonly voicedOfBarPct: number } {
  if (newLineCount <= 0 || maxSpeakerNewLines <= 0) {
    return { totalPct: 0, voicedOfBarPct: 0 };
  }
  const totalPct = Math.max(
    2,
    Math.min(100, Math.round((newLineCount / maxSpeakerNewLines) * 100)),
  );
  const clampedVoiced = Math.max(0, Math.min(newLineCount, newVoicedLineCount));
  if (clampedVoiced === 0) {
    return { totalPct, voicedOfBarPct: 0 };
  }
  const voicedOfBarPct = Math.max(
    2,
    Math.min(100, Math.round((clampedVoiced / newLineCount) * 100)),
  );
  return { totalPct, voicedOfBarPct };
}

export const MAX_VISIBLE_REDACTED_METADATA_SPEAKERS = 5;

export interface RedactedMetadataCastView {
  readonly visible: readonly string[];
  readonly overflowCount: number;
}

export function findNarratorDividerNodeIds(
  conversation: Pick<ConversationView, "origin_kind" | "has_dialog_chains" | "lines">,
): ReadonlySet<number> {
  if (conversation.origin_kind !== "narrator" || !conversation.has_dialog_chains) {
    return new Set<number>();
  }
  const lines = conversation.lines ?? [];
  if (lines.length <= 1) {
    return new Set<number>();
  }
  const referenced = new Set<number>();
  for (const line of lines) {
    for (const targetId of line.next_dialog_ids ?? []) {
      if (targetId !== line.dialog_node_id) {
        referenced.add(targetId);
      }
    }
  }
  const dividerNodeIds = new Set<number>();
  for (let i = 1; i < lines.length; i += 1) {
    const nodeId = lines[i]!.dialog_node_id;
    if (!referenced.has(nodeId)) {
      dividerNodeIds.add(nodeId);
    }
  }
  return dividerNodeIds;
}

export function hasConversationMetaStrip(
  conversation: Pick<ConversationView, "origin_kind" | "origin_label" | "conditions">,
): boolean {
  return (
    (conversation.origin_kind !== null && conversation.origin_kind !== undefined) ||
    Boolean(conversation.origin_label && conversation.origin_label.trim().length > 0) ||
    (conversation.conditions?.length ?? 0) > 0
  );
}

export function getRedactedMetadataCast(
  talk: Pick<RedactedTalkView, "has_unredacted_speakers" | "metadata_speakers">,
  maxVisible = MAX_VISIBLE_REDACTED_METADATA_SPEAKERS,
): RedactedMetadataCastView | null {
  if (talk.has_unredacted_speakers) {
    return null;
  }
  const names = (talk.metadata_speakers ?? []).filter((name) => name.trim().length > 0);
  if (names.length === 0) {
    return null;
  }
  const limit = Math.max(1, maxVisible);
  return {
    visible: names.slice(0, limit),
    overflowCount: Math.max(0, names.length - limit),
  };
}

export function scrollElementIntoViewAsync(
  element: Element,
  options: ScrollIntoViewOptions = { behavior: "smooth", block: "center" },
): Promise<void> {
  const maybePromise: unknown = element.scrollIntoView(options);
  if (maybePromise instanceof Promise) {
    return maybePromise.then(() => undefined);
  }
  if (typeof window === "undefined") {
    return Promise.resolve();
  }
  return new Promise<void>((resolve) => {
    let timerId: ReturnType<typeof setTimeout> | null = null;
    const finish = (): void => {
      if (timerId !== null) {
        clearTimeout(timerId);
        timerId = null;
      }
      window.removeEventListener("scrollend", finish);
      window.removeEventListener("scroll", onScroll);
      resolve();
    };
    const onScroll = (): void => {
      if (timerId !== null) {
        clearTimeout(timerId);
      }
      timerId = setTimeout(finish, 100);
    };
    window.addEventListener("scrollend", finish, { once: true });
    window.addEventListener("scroll", onScroll, { passive: true });
    timerId = setTimeout(finish, 100);
  });
}
