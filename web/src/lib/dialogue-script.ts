import type * as G from "@/generated/types";
import type { Messages, UiLang } from "@/lib/i18n.svelte.ts";
import type { FormattedSpeakerSignals, SpeakerFields } from "@/lib/text-render.ts";
import { clamp, findDuplicates, pushMap } from "@/lib/utils.ts";

type Line = G.DialogueLineView;
type Conv = G.ConversationView;
type Sub = G.SubtitleView;
type Talk = G.RedactedTalkView;
type Voice = G.DialogueVoiceRefView;
type Bounded = G.QuestCollectionContent | G.FlatCollectionContent;
type ClEntry = G.DialogueChangelogEntry;
type ChangeKind = "added" | "modified" | null;
type CueRef = Pick<G.RedactedVoiceCueView, "voice_dir" | "voice_token">;
type HasChange = Readonly<{
  change?: { readonly kind?: string | null } | null;
  secondary?: { readonly change?: { readonly kind?: string | null } | null } | null;
}>;
export type ExitSinkHint = Readonly<{
  targetNodeId: number;
  text: string;
  secondaryText: string | null;
}>;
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
const VOICE_TAKE_RE = /^(?:\d+[a-z]?|[a-z])$/i;
const NO_HINTS: readonly ExitSinkHint[] = [];
const SPEAKER_KEYS = ["speaker_name", "override_speaker_name", "title_speaker_name"] as const;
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

export type InlineChangeBadge = Readonly<{
  kind: "added" | "modified";
  tone: "add" | "mod";
  localePrefix: string | null;
}>;

const resolveChange = (it: HasChange): ChangeKind => {
  const [p, s] = [it.change?.kind, it.secondary?.change?.kind];
  return p === "modified" || s === "modified"
    ? "modified"
    : p === "added" || s === "added"
      ? "added"
      : null;
};
export const resolveLineChangeKind: (line: Line) => ChangeKind = resolveChange;
export const resolveSubtitleChangeKind: (subtitle: Sub) => ChangeKind = resolveChange;

export function resolveInlineChangeBadges(
  priChg: "added" | "modified" | null | undefined,
  secChg: "added" | "modified" | null | undefined,
  primaryLocale: string,
  secondaryLocale: string | null,
): readonly InlineChangeBadge[] {
  const pri = priChg ?? null;
  const sec = secondaryLocale !== null ? (secChg ?? null) : null;
  const mk = (kind: "added" | "modified", localePrefix: string | null): InlineChangeBadge => ({
    kind,
    tone: kind === "added" ? "add" : "mod",
    localePrefix,
  });
  if (secondaryLocale === null) return pri !== null ? [mk(pri, null)] : [];
  if (pri !== null && pri === sec) return [mk(pri, null)];
  const badges: InlineChangeBadge[] = [];
  if (pri !== null) badges.push(mk(pri, primaryLocale));
  if (sec !== null) badges.push(mk(sec, secondaryLocale));
  return badges;
}

export function buildSpeakerTooltip(
  sig: FormattedSpeakerSignals | null,
  uiLang: UiLang,
  t: Messages,
) {
  if (!sig) return undefined;
  const [sep, r] = [uiLang === "zh-Hans" ? "：" : ": ", t.search.results];
  const title =
    sig.title ?? (sig.primary === null && sig.override === null ? sig.displayName : null);
  const rows = [
    [r.speakerRoleLabel, sig.primary],
    [r.speakerOverrideLabel, sig.override],
    [r.speakerTitleLabel, title],
  ] as const;
  return rows.flatMap(([l, v]) => (v !== null ? [`${l}${sep}${v}`] : [])).join(" · ") || undefined;
}

const sameSpeaker = (a?: SpeakerFields | null, b?: SpeakerFields | null) =>
  SPEAKER_KEYS.every((k) => (a?.[k] ?? null) === (b?.[k] ?? null));

export function prepareConversationLines(lines: readonly Line[]) {
  if (!lines.length) return [];
  const idxByNode = new Map<number, number>();
  lines.forEach((l, i) => idxByNode.has(l.dialog_node_id) || idxByNode.set(l.dialog_node_id, i));
  const parentCount = new Int32Array(lines.length);
  const fwd = lines.map((line, i) => {
    const kids = [
      ...new Set(
        (line.next_dialog_ids ?? [])
          .map((id) => idxByNode.get(id))
          .filter((t): t is number => t !== undefined && t > i),
      ),
    ];
    kids.forEach((t) => (parentCount[t]! += 1));
    return kids;
  });
  const isSink = (i: number) =>
    Boolean(lines[i]!.is_choice) && !fwd[i]!.length && !lines[i]!.back_edge_ids?.length;
  const hoisted = new Set<number>();
  const paired = new Map<number, number[]>();
  const hints = new Map<number, ExitSinkHint[]>();
  for (const kids of fwd) {
    if (kids.length <= 1) continue;
    const [sinks, conts] = [kids.filter(isSink), kids.filter((c) => !isSink(c))];
    if (conts.length !== 1 || !sinks.length) continue;
    const cont = conts[0]!;
    for (const sink of sinks) {
      const pc = parentCount[sink]!;
      if (lines[cont]!.is_choice && pc === 1) {
        hoisted.add(sink);
        pushMap(paired, cont, sink);
      } else if (pc > 1) {
        const sl = lines[sink]!;
        if (!hints.get(cont)?.some((e) => e.targetNodeId === sl.dialog_node_id))
          pushMap(hints, cont, {
            targetNodeId: sl.dialog_node_id,
            text: sl.text ?? "",
            secondaryText: sl.secondary?.text ?? null,
          });
      }
    }
  }
  return lines.flatMap((line, i) => {
    if (hoisted.has(i)) return [];
    const d = line.branch_depth ?? 0;
    const ex = (paired.get(i) ?? []).map((e) => ({
      line: lines[e]!,
      isPairedExit: true,
      displayDepth: d,
      exitHints: NO_HINTS,
    }));
    return [
      { line, isPairedExit: false, displayDepth: d, exitHints: hints.get(i) ?? NO_HINTS },
      ...ex,
    ];
  });
}

export function groupConversationLines(lines: readonly Line[], hasSecondary: boolean) {
  const prep = prepareConversationLines(lines);
  const mk = (it: (typeof prep)[number], i: number) => {
    const { line: l, isPairedExit, displayDepth: branchDepth, exitHints } = it;
    const s = l.secondary;
    return {
      id: `${l.conversation_key}#${l.dialog_node_id}#${i}`,
      isChoice: Boolean(l.is_choice),
      isPairedExit,
      branchDepth,
      speakerName: l.speaker_name ?? null,
      overrideSpeakerName: l.override_speaker_name ?? null,
      titleSpeakerName: l.title_speaker_name ?? null,
      secondarySpeakerName: s?.speaker_name ?? null,
      secondaryOverrideSpeakerName: s?.override_speaker_name ?? null,
      secondaryTitleSpeakerName: s?.title_speaker_name ?? null,
      lines: [l] as Line[],
      exitHints,
    };
  };
  const groups: ReturnType<typeof mk>[] = [];
  let prevOpen = false;
  prep.forEach((it, i) => {
    const l = it.line;
    const open = !l.is_choice && !it.isPairedExit && !it.exitHints.length;
    const prev = groups.at(-1);
    const pl = prev?.lines.at(-1);
    const ok = prevOpen && prev && pl && open && prev.branchDepth === it.displayDepth;
    if (ok && sameSpeaker(pl, l) && (!hasSecondary || sameSpeaker(pl.secondary, l.secondary)))
      prev.lines.push(l);
    else groups.push(mk(it, i));
    prevOpen = open && !l.back_edge_ids?.length;
  });
  return groups;
}

const sqLabel = (d?: string, sd?: string) => (d ?? "").trim() || (sd ?? "").trim();

export function coalesceQuestSubquests(subquests: readonly G.SubquestView[], hasSec: boolean) {
  const vis = subquests
    .map((sq) => ({
      sq,
      pri: sqLabel(sq.desc, sq.step_desc),
      sec:
        (hasSec && sq.secondary ? sqLabel(sq.secondary.desc, sq.secondary.step_desc) : "") || null,
      has: Boolean(sq.conversations?.length || sq.subtitles?.length || sq.redacted_talks?.length),
    }))
    .filter((x) => x.pri || x.has);
  const out = [];
  for (let i = 0; i < vis.length;) {
    const f = vis[i]!;
    let j = i + 1;
    while (f.pri && j < vis.length && vis[j]!.pri === f.pri && (!hasSec || vis[j]!.sec === f.sec))
      j += 1;
    const run = vis.slice(i, (i = j));
    const cIdxs = run.flatMap((x, k) => (x.has ? [k] : []));
    const hasContent = cIdxs.length > 0;
    for (let p = 0; p < Math.max(1, cIdxs.length); p += 1) {
      const o = hasContent ? run[cIdxs[p]!]!.sq : f.sq;
      const [s, e] = [
        hasContent && p ? cIdxs[p - 1]! + 1 : 0,
        !hasContent || p === cIdxs.length - 1 ? run.length : cIdxs[p]! + 1,
      ];
      out.push({
        subquestId: o.subquest_id,
        subquestIds: run.slice(s, e).map((r) => r.sq.subquest_id),
        subOrder: o.sub_order,
        label: f.pri || `#${f.sq.sub_order}`,
        secondaryLabel: f.sec,
        hasContent,
        conversations: o.conversations ?? [],
        subtitles: o.subtitles ?? [],
        redactedTalks: o.redacted_talks ?? [],
      });
    }
  }
  return out;
}

export function interleaveSubquestContent(convs: readonly Conv[], subs: readonly Sub[]) {
  const convItems = convs.map((conversation, slot) => ({
    slot,
    seq: -Infinity,
    item: {
      kind: "conversation" as const,
      key: `conv:${conversation.conversation_key}`,
      conversation,
    },
  }));
  const subItems = subs.map((subtitle) => {
    const t = subtitle.after_conv_seq_idx;
    let [slot, best] = [t == null ? convs.length : -1, -Infinity];
    if (t != null && t >= 0)
      convs.forEach((c, i) => {
        const seq = c.seq_idx ?? 0;
        if (seq <= t && seq >= best) [slot, best] = [i, seq];
      });
    const item = {
      kind: "subtitle" as const,
      key: `sub:${subtitle.cutscene_id}:${subtitle.text_key}`,
      subtitle,
    };
    return { slot, seq: t ?? Infinity, item };
  });
  return [...convItems, ...subItems]
    .toSorted((a, b) => a.slot - b.slot || a.seq - b.seq)
    .map((x) => x.item);
}

const countRedacted = (talks: readonly Talk[]) =>
  talks.reduce((a, t) => a + (t.line_count ?? t.lines?.length ?? 0), 0);
export const findDuplicateConversationNodeIds = (convs: readonly Conv[]) =>
  findDuplicates(convs.flatMap((c) => (c.lines ?? []).map((l) => l.dialog_node_id)));

export function flattenBoundedScript(content: Bounded) {
  const speakerLineIndices = new Map<string, number[]>();
  let nextIdx = 0;
  const collectConvs = (
    convs: readonly Conv[],
    subquestId: number | null,
    subquestLabel: string | null,
    isUnattached: boolean,
  ) =>
    convs.flatMap((c) =>
      prepareConversationLines(c.lines ?? []).map(({ line }) => {
        const globalIndex = nextIdx++;
        if (line.speaker_name) pushMap(speakerLineIndices, line.speaker_name, globalIndex);
        return {
          globalIndex,
          convKey: c.conversation_key,
          nodeId: line.dialog_node_id,
          line,
          subquestId,
          subquestLabel,
          isUnattached,
          changeKind: resolveChange(line),
        };
      }),
    );
  const collectSubs = (subs: readonly Sub[], subquestId: number | null) =>
    subs.flatMap((s) => {
      const changeKind = resolveChange(s);
      return changeKind
        ? [{ domId: `subtitle-${s.cutscene_id}-${s.text_key}`, subquestId, changeKind }]
        : [];
    });

  const isQuest = content.content_kind === "quest";
  const steps = isQuest
    ? coalesceQuestSubquests(content.subquests ?? [], content.secondary_locale != null)
    : [];
  const subquestIdToAnchorId = new Map(
    steps.flatMap((s) => s.subquestIds.map((id) => [id, s.subquestId] as const)),
  );
  const stepLines: ReturnType<typeof collectConvs> = [];
  const stepChangedSubs: ReturnType<typeof collectSubs> = [];
  const outline = steps.map((s) => {
    const start = nextIdx;
    const curLines = collectConvs(s.conversations, s.subquestId, s.label, false);
    stepLines.push(...curLines);
    const curSubs = collectSubs(s.subtitles, s.subquestId);
    stepChangedSubs.push(...curSubs);
    const [lineCount, redactedLineCount] = [nextIdx - start, countRedacted(s.redactedTalks)];
    const addedCount =
      curLines.filter((l) => l.changeKind === "added").length +
      curSubs.filter((c) => c.changeKind === "added").length;
    const modifiedCount =
      curLines.filter((l) => l.changeKind === "modified").length +
      curSubs.filter((c) => c.changeKind === "modified").length;
    return {
      subquestId: s.subquestId,
      subOrder: s.subOrder,
      label: s.label,
      secondaryLabel: s.secondaryLabel,
      lineCount,
      subtitleCount: s.subtitles.length,
      redactedLineCount,
      addedCount,
      modifiedCount,
      hasDialogue: Boolean(lineCount || s.subtitles.length || redactedLineCount),
      firstLineIndex: lineCount > 0 ? start : null,
      fraction: 0,
    };
  });
  const [unConvs, unSubs, unRed] = isQuest
    ? [
        content.unattached_conversations ?? [],
        content.unattached_subtitles ?? [],
        content.unattached_redacted_talks ?? [],
      ]
    : [[], [], []];
  const unStart = nextIdx;
  const unLines = isQuest ? collectConvs(unConvs, null, null, true) : [];
  const unChangedSubs = isQuest ? collectSubs(unSubs, null) : [];
  const lines = isQuest
    ? [...stepLines, ...unLines]
    : collectConvs(content.conversations ?? [], null, null, false);
  const total = Math.max(1, lines.length);
  for (const o of outline) if (o.firstLineIndex !== null) o.fraction = o.firstLineIndex / total;
  const changedSubtitles = isQuest ? [...stepChangedSubs, ...unChangedSubs] : [];
  const unattachedSummary =
    isQuest && (unConvs.length || unSubs.length || unRed.length)
      ? {
          convCount: unConvs.length,
          lineCount: nextIdx - unStart,
          subtitleCount: unSubs.length,
          redactedTalkCount: unRed.length,
          redactedLineCount: countRedacted(unRed),
          addedCount:
            unLines.filter((l) => l.changeKind === "added").length +
            unChangedSubs.filter((c) => c.changeKind === "added").length,
          modifiedCount:
            unLines.filter((l) => l.changeKind === "modified").length +
            unChangedSubs.filter((c) => c.changeKind === "modified").length,
        }
      : null;
  const countKind = (k: "added" | "modified") =>
    lines.filter((l) => l.changeKind === k).length +
    changedSubtitles.filter((s) => s.changeKind === k).length;
  return {
    steps,
    subquestIdToAnchorId,
    lines,
    duplicateNodeIds: findDuplicates(lines.map((l) => l.nodeId)),
    outline,
    unattachedSummary,
    changedLineIndices: lines.flatMap((l, i) => (l.changeKind ? [i] : [])),
    changedSubtitles,
    addedCount: countKind("added"),
    modifiedCount: countKind("modified"),
    speakerLineIndices: speakerLineIndices as ReadonlyMap<string, readonly number[]>,
  };
}

function assignPalette(ranked: readonly string[], sel: readonly string[], hov: string | null) {
  const len = SPEAKER_PALETTE.length;
  const map = new Map<string, string>(ranked.slice(0, len).map((k, i) => [k, SPEAKER_PALETTE[i]!]));
  const active = new Set(sel.flatMap((k) => (map.has(k) ? [map.get(k)!] : [])));
  let idx = 0;
  for (const key of hov !== null ? [...sel, hov] : sel) {
    if (map.has(key)) continue;
    const off = SPEAKER_PALETTE.findIndex((_, s) => !active.has(SPEAKER_PALETTE[(idx + s) % len]!));
    const pos = (idx + Math.max(0, off)) % len;
    idx = (pos + 1) % len;
    active.add(SPEAKER_PALETTE[pos]!);
    map.set(key, SPEAKER_PALETTE[pos]!);
  }
  return map as ReadonlyMap<string, string>;
}
export const assignSpeakerColors = (
  speakers: readonly G.CollectionSpeakerBreakdown[],
  sel: readonly string[],
  hov: string | null = null,
) =>
  assignPalette(
    speakers.filter((s) => !s.is_metadata_fallback).map((s) => s.name),
    sel,
    hov,
  );
export const assignVoiceCueColors = (
  cues: readonly CueRef[],
  sel: readonly string[],
  hov: string | null = null,
) => assignPalette(cues.map(voiceCueKey), sel, hov);

export function buildSpeakerSparklines(
  total: number,
  indicesMap: ReadonlyMap<string, readonly number[]>,
  bins = 28,
): ReadonlyMap<string, readonly number[]> {
  const res = new Map<string, readonly number[]>();
  if (total <= 0 || bins <= 0) return res;
  for (const [speaker, indices] of indicesMap) {
    const counts = new Array<number>(bins).fill(0);
    let max = 1;
    for (const idx of indices) {
      const bin = Math.min(bins - 1, Math.floor((idx / total) * bins));
      max = Math.max(max, (counts[bin] = counts[bin]! + 1));
    }
    res.set(
      speaker,
      counts.map((c) => (c ? Math.max(0.24, c / max) : 0)),
    );
  }
  return res;
}

type Band = {
  startFrac: number;
  endFrac: number;
  color: string;
  isMuted: boolean;
  speakerName: string | null;
};
type MinimapTick = Readonly<{
  posFrac: number;
  kind: "added" | "modified";
  convKey: string;
  nodeId: number;
  visibleIndex: number;
}>;
type MinimapItem = Readonly<{
  subquestId: number | null;
  subquestLabel: string | null;
  isUnattached: boolean;
}>;

function buildMinimap<T extends MinimapItem>(
  visibleLines: readonly T[],
  colors: ReadonlyMap<string, string>,
  selected: ReadonlySet<string>,
  hovered: string | null,
  forEachKey: (line: T, emit: (key: string, label?: string) => void) => void,
  changeTicks: readonly MinimapTick[] = [],
) {
  const total = visibleLines.length;
  const focus = new Set(hovered !== null ? [...selected, hovered] : selected);
  const [hasFocus, slotCount] = [focus.size > 0, Math.min(total, 140)];
  const bands: Band[] = [];
  for (let slot = 0; slot < slotCount; slot += 1) {
    const sIdx = Math.floor((slot / slotCount) * total);
    const eIdx = Math.max(sIdx + 1, Math.floor(((slot + 1) / slotCount) * total));
    const counts = new Map<string, [number, string?]>();
    let [chosen, best]: [string | null, number] = [null, 0];
    for (let i = sIdx; i < eIdx; i += 1) {
      forEachKey(visibleLines[i]!, (k, lbl) => {
        const prev = counts.get(k);
        const next = (prev?.[0] ?? 0) + 1;
        counts.set(k, [next, lbl ?? prev?.[1]]);
        if (hasFocus && focus.has(k) && next > best) [chosen, best] = [k, next];
      });
    }
    if (!hasFocus) for (const [k, [cnt]] of counts) if (cnt > best) [chosen, best] = [k, cnt];
    const isMuted = hasFocus && chosen === null;
    const color =
      chosen === null
        ? NEUTRAL_MINIMAP_BAND_COLOR
        : (colors.get(chosen) ?? (hasFocus ? "var(--primary)" : NEUTRAL_MINIMAP_BAND_COLOR));
    const speakerName = chosen !== null ? (counts.get(chosen)?.[1] ?? chosen) : null;
    const [startFrac, endFrac] = [slot / slotCount, (slot + 1) / slotCount];
    const p = bands.at(-1);
    if (p && p.color === color && p.isMuted === isMuted && p.speakerName === speakerName)
      p.endFrac = endFrac;
    else bands.push({ startFrac, endFrac, color, isMuted, speakerName });
  }
  let [prevSub, firstUn]: [number | null, number | null] = [null, null];
  const dividers = visibleLines.flatMap((it, i) => {
    if (firstUn === null && it.isUnattached) firstUn = i;
    if (it.subquestId === null || it.subquestId === prevSub) return [];
    prevSub = it.subquestId;
    const label = it.subquestLabel ?? `#${it.subquestId}`;
    return i > 0 ? [{ posFrac: i / total, label, subquestId: it.subquestId }] : [];
  });
  return {
    totalVisibleLines: total,
    bands: bands as readonly Band[],
    changeTicks: total ? changeTicks : [],
    dividers,
    unattachedStartFrac: firstUn !== null ? firstUn / total : null,
  };
}
export function buildMinimapModel(
  lines: readonly FlatScriptLine[],
  colors: ReadonlyMap<string, string>,
  sel: ReadonlySet<string>,
  hov: string | null,
  showTicks: boolean,
): MinimapModel {
  const ticks: MinimapTick[] = [];
  if (showTicks) {
    for (let i = 0; i < lines.length; i += 1) {
      const { changeKind: kind, convKey, nodeId } = lines[i]!;
      if (kind)
        ticks.push({ posFrac: (i + 0.5) / lines.length, kind, convKey, nodeId, visibleIndex: i });
    }
  }
  const emit = (it: FlatScriptLine, cb: (k: string) => void) =>
    it.line.speaker_name && cb(it.line.speaker_name);
  return buildMinimap(lines, colors, sel, hov, emit, ticks);
}
export const buildRedactedMinimapModel = (
  lines: readonly FlatRedactedLine[],
  colors: ReadonlyMap<string, string>,
  sel: ReadonlySet<string>,
  hov: string | null,
): MinimapModel =>
  buildMinimap(lines, colors, sel, hov, (l, cb) =>
    l.cueKeys.forEach((k) =>
      cb(k, l.primaryCueKey === k ? (l.primaryCueLabel ?? undefined) : undefined),
    ),
  );

export function groupChangelogEntries(entries: readonly ClEntry[]) {
  const [updatedBounded, unboundedPools, newStandalone]: [ClEntry[], ClEntry[], ClEntry[]] = [
    [],
    [],
    [],
  ];
  const [byChapter, byTag] = [new Map<number, ClEntry[]>(), new Map<string, ClEntry[]>()];
  for (const e of entries) {
    if (!e.is_bounded) unboundedPools.push(e);
    else if (!e.is_new_collection) updatedBounded.push(e);
    else if (e.collection.chapter_id != null) pushMap(byChapter, e.collection.chapter_id, e);
    else if (e.collection.quest_tag) pushMap(byTag, e.collection.quest_tag, e);
    else newStandalone.push(e);
  }
  const sum = (xs: readonly ClEntry[]) => ({
    totalNewLines: xs.reduce((a, x) => a + x.new_line_count, 0),
    totalModifiedLines: xs.reduce((a, x) => a + x.modified_line_count, 0),
    totalRedactedLines: xs.reduce((a, x) => a + (x.redacted_line_count ?? 0), 0),
  });
  const newChapterGroups = [...byChapter].map(([chapterId, list]) => {
    const { chapter_num, chapter_title, quest_family } = list[0]!.collection;
    return {
      chapterId,
      chapterNum: chapter_num ?? null,
      chapterTitle: chapter_title ?? null,
      questFamily: quest_family ?? null,
      entries: list,
      ...sum(list),
    };
  });
  const newTagGroups = [...byTag]
    .map(([tag, list]) => ({ tag, entries: list, ...sum(list) }))
    .toSorted((a, b) => b.entries.length - a.entries.length || a.tag.localeCompare(b.tag));
  return { updatedBounded, newChapterGroups, newTagGroups, newStandalone, unboundedPools };
}

type SpeakerMatch = Pick<
  G.CollectionSpeakerBreakdown,
  "name" | "override_variants" | "title_variants"
>;
export function matchesSpeakerQuery(sp: SpeakerMatch, rawQuery: string): boolean {
  const q = rawQuery.trim().toLowerCase();
  return (
    !q ||
    [
      sp.name,
      ...(sp.override_variants ?? []).map((v) => v.name),
      ...(sp.title_variants ?? []).map((v) => v.name),
    ].some((n) => n.toLowerCase().includes(q))
  );
}

function extractStemToken(stem: string): string {
  const toks = stem.split("_").filter(Boolean);
  let i = toks.length - 1;
  while (i > 0 && VOICE_TAKE_RE.test(toks[i]!)) i -= 1;
  if (i > 0 && toks[i]!.toLowerCase() === "modal") i -= 1;
  return toks[i] ?? "";
}
export function parseVoiceCueToken(sourceFile: string): readonly [string, string] {
  const parts = sourceFile.split("/").filter(Boolean);
  if (!parts.length) return ["", ""];
  const stem = parts.at(-1)!;
  if (parts.length === 1) return ["", extractStemToken(stem)];
  if (parts.length === 2) {
    const toks = stem.split("_").filter(Boolean);
    return [parts[0]!, toks.length >= 2 && toks[0]!.toLowerCase() === "vo" ? toks[1]! : stem];
  }
  const [parent, gp] = [parts.at(-2)!, parts.at(-3)!];
  const pLow = parent.toLowerCase();
  if (pLow.startsWith("npc_"))
    return [gp.toLowerCase() === "vo_npc" ? gp : parent, extractStemToken(stem)];
  if (pLow !== "vo_npc" && pLow !== "vo_cs" && pLow.startsWith("vo_") && parent.length > 3)
    return [parent, parent.slice(3)];
  return [parent, extractStemToken(stem)];
}
export const voiceCueKey = (c: CueRef) => `${c.voice_dir}:${c.voice_token}`;

export function extractNodeVoiceCues(voices?: readonly Voice[]) {
  if (!voices?.length) return [];
  type Cue = { voice_dir: string; voice_token: string; key: string; label: string };
  const [seen, pairs] = [new Map<string, Cue>(), new Map<string, [string[], string[]]>()];
  const add = (voice_dir: string, voice_token: string, label?: string) => {
    const key = `${voice_dir}:${voice_token}`;
    if (!seen.has(key))
      seen.set(key, {
        voice_dir,
        voice_token,
        key,
        label: label ?? formatVoiceCueLabel({ voice_dir, voice_token }),
      });
    return key;
  };
  for (const v of voices) {
    const [dir, tok] = parseVoiceCueToken(v.source_file);
    const key = add(dir, tok);
    const [dLow, tLow] = [dir.toLowerCase(), tok.toLowerCase()];
    if (tLow !== "hero" && tLow !== "heroine") continue;
    const grp = dLow === `vo_${tLow}` ? "" : dLow;
    const pair = pairs.get(grp) ?? [[], []];
    pairs.set(grp, pair);
    pair[tLow === "hero" ? 0 : 1].push(key);
  }
  for (const [grp, [hKeys, heKeys]] of pairs) {
    if (!hKeys.length || !heKeys.length) continue;
    const dirs = [...new Set([...hKeys, ...heKeys])].flatMap((k) => {
      const e = seen.get(k);
      seen.delete(k);
      return e ? [e.voice_dir] : [];
    });
    const dir = grp ? (dirs.sort()[0] ?? "") : HERO_MERGED_DIR;
    add(dir, HERO_MERGED_TOKEN, grp ? undefined : HERO_MERGED_DIR);
  }
  return [...seen.values()];
}
export const redactedTalkMatchesAnyVoiceCue = (t: Pick<Talk, "lines">, sel: ReadonlySet<string>) =>
  !sel.size ||
  (t.lines ?? []).some((l) => extractNodeVoiceCues(l.voices).some((c) => sel.has(c.key)));
export const redactedTalkMatchesVoiceCue = (t: Pick<Talk, "lines">, cue: CueRef) =>
  redactedTalkMatchesAnyVoiceCue(t, new Set([voiceCueKey(cue)]));

export function getRedactedTalkVoiceCues(talk: Pick<Talk, "lines">) {
  const counts = new Map<
    string,
    ReturnType<typeof extractNodeVoiceCues>[number] & { count: number }
  >();
  for (const line of talk.lines ?? []) {
    for (const tok of extractNodeVoiceCues(line.voices)) {
      const cur = counts.get(tok.key);
      if (cur) cur.count += 1;
      else counts.set(tok.key, { ...tok, count: 1 });
    }
  }
  return [...counts.values()].toSorted(
    (a, b) =>
      b.count - a.count ||
      a.voice_dir.localeCompare(b.voice_dir) ||
      a.voice_token.localeCompare(b.voice_token),
  );
}
export function resolveVoiceCueParam(cues: readonly G.RedactedVoiceCueView[], raw?: string | null) {
  const s = raw?.trim();
  if (!s) return null;
  const find = (norm: (x: string) => string, t: string) =>
    cues.find((c) => norm(formatVoiceCueLabel(c)) === t || norm(voiceCueKey(c)) === t);
  const hit = find((x) => x, s) ?? find((x) => x.toLowerCase(), s.toLowerCase());
  return hit ? voiceCueKey(hit) : null;
}

export function flattenRedactedScript(
  content: Bounded | null,
  steps: readonly CoalescedSubquestStep[],
) {
  const cueLineIndices = new Map<string, number[]>();
  type Row = readonly [Talk, number | null, string | null, boolean];
  const mk = (
    ts: readonly Talk[] | undefined,
    id: number | null,
    lbl: string | null,
    un: boolean,
  ): Row[] => (ts ?? []).map((t) => [t, id, lbl, un]);
  const talks: Row[] = !content
    ? []
    : content.content_kind === "quest"
      ? [
          ...steps.flatMap((s) => mk(s.redactedTalks, s.subquestId, s.label, false)),
          ...mk(content.unattached_redacted_talks, null, null, true),
        ]
      : mk(content.redacted_talks, null, null, false);
  let nextIdx = 0;
  const lines = [];
  for (const [talk, subquestId, subquestLabel, isUnattached] of talks) {
    const tid = talk.redacted_talk_id;
    for (const line of talk.lines ?? []) {
      const globalIndex = nextIdx++;
      const cues = extractNodeVoiceCues(line.voices);
      cues.forEach((c) => pushMap(cueLineIndices, c.key, globalIndex));
      lines.push({
        globalIndex,
        redactedTalkId: tid,
        lineSeqIdx: line.seq_idx,
        nodeId: line.dialog_node_id,
        domKey: `redacted-${tid}-${line.dialog_node_id}-${line.seq_idx}`,
        cueKeys: cues.map((c) => c.key) as readonly string[],
        primaryCueKey: cues[0]?.key ?? null,
        primaryCueLabel: cues[0]?.label ?? null,
        subquestId,
        subquestLabel,
        isUnattached,
      });
    }
  }
  return {
    lines,
    cueLineIndices: cueLineIndices as ReadonlyMap<string, readonly number[]>,
    allTalkIds: talks.map(([t]) => t.redacted_talk_id) as readonly number[],
  };
}

export function formatVoiceCueLabel(cue: CueRef): string {
  const [dir, tok] = [cue.voice_dir.trim(), cue.voice_token.trim()];
  if (!dir || !tok) return dir || tok;
  const [dLow, tLow] = [dir.toLowerCase(), tok.toLowerCase()];
  return dLow === `vo_${tLow}` || dLow === tLow ? dir : `${dir}/${tok}`;
}
type ExpandTalk = Pick<Talk, "voiced_line_count" | "has_unredacted_speakers">;
export const shouldAutoExpandRedactedTalk = (t: ExpandTalk) =>
  (t.voiced_line_count ?? 0) > 0 || Boolean(t.has_unredacted_speakers);
export const shouldInitiallyExpandRedactedTalk = (
  t: ExpandTalk,
  total: number,
  limit = DEFAULT_REDACTED_AUTO_EXPAND_LIMIT,
) => total <= limit && shouldAutoExpandRedactedTalk(t);
const genderRank = (g?: number) => (g === 2 ? 0 : g === 1 ? 1 : 2);
export const orderVoiceRefs = (voices?: readonly Voice[]): readonly Voice[] =>
  !voices || voices.length <= 1
    ? (voices ?? [])
    : voices.toSorted((a, b) => genderRank(a.gender) - genderRank(b.gender));
export const splitVoicePath = (src: string) => {
  const i = src.lastIndexOf("/");
  return i < 0
    ? { dir: "", filename: src }
    : { dir: src.slice(0, i + 1), filename: src.slice(i + 1) };
};
export function computeSpeakerVoicedBarPercents(
  newLines: number,
  newVoiced: number,
  maxNew: number,
) {
  if (newLines <= 0 || maxNew <= 0) return { totalPct: 0, voicedOfBarPct: 0 };
  const pct = (n: number, d: number) => clamp(Math.round((n / d) * 100), 2, 100);
  const voiced = clamp(newVoiced, 0, newLines);
  return { totalPct: pct(newLines, maxNew), voicedOfBarPct: voiced ? pct(voiced, newLines) : 0 };
}
export function findNarratorDividerNodeIds(
  conv: Pick<Conv, "origin_kind" | "has_dialog_chains" | "lines">,
): ReadonlySet<number> {
  const lines = conv.lines ?? [];
  if (conv.origin_kind !== "narrator" || !conv.has_dialog_chains || lines.length <= 1)
    return new Set();
  const refs = new Set(
    lines.flatMap((l) => (l.next_dialog_ids ?? []).filter((id) => id !== l.dialog_node_id)),
  );
  return new Set(
    lines
      .slice(1)
      .map((l) => l.dialog_node_id)
      .filter((id) => !refs.has(id)),
  );
}
export const hasConversationMetaStrip = (
  c: Pick<Conv, "origin_kind" | "origin_label" | "conditions">,
) => c.origin_kind != null || Boolean(c.origin_label?.trim()) || (c.conditions?.length ?? 0) > 0;
export function getRedactedMetadataCast(
  talk: Pick<Talk, "has_unredacted_speakers" | "metadata_speakers">,
  maxVisible = 5,
) {
  const names = talk.has_unredacted_speakers
    ? []
    : (talk.metadata_speakers ?? []).filter((n) => n.trim());
  if (!names.length) return null;
  const limit = Math.max(1, maxVisible);
  return { visible: names.slice(0, limit), overflowCount: Math.max(0, names.length - limit) };
}

type ChipAcc = { addedCount: number; modifiedCount: number; isMetadataFallback: boolean };
export function mergeEntrySpeakerChips(
  entry: Pick<ClEntry, "added_speakers" | "modified_speakers">,
) {
  const byName = new Map<string, ChipAcc>();
  for (const [list, isMod] of [
    [entry.added_speakers, false],
    [entry.modified_speakers, true],
  ] as const) {
    for (const sp of list ?? []) {
      const prev = byName.get(sp.name);
      const cur = prev ?? {
        addedCount: 0,
        modifiedCount: 0,
        isMetadataFallback: Boolean(sp.is_metadata_fallback),
      };
      if (!prev) byName.set(sp.name, cur);
      if (isMod) cur.modifiedCount += sp.line_count;
      else cur.addedCount += sp.line_count;
      if (prev)
        cur.isMetadataFallback &&= isMod ? sp.line_count <= 0 : Boolean(sp.is_metadata_fallback);
    }
  }
  const rows = [...byName].map(([name, c]) => ({
    ...c,
    name,
    isMetadataFallback: !c.addedCount && !c.modifiedCount && c.isMetadataFallback,
  }));
  return rows.toSorted(
    (a, b) =>
      Number(a.isMetadataFallback) - Number(b.isMetadataFallback) ||
      b.addedCount + b.modifiedCount - (a.addedCount + a.modifiedCount) ||
      b.addedCount - a.addedCount ||
      (a.name < b.name ? -1 : a.name > b.name ? 1 : 0),
  );
}

export function scrollElementIntoViewAsync(
  element: Element,
  options: ScrollIntoViewOptions = { behavior: "smooth", block: "center" },
): Promise<void> {
  const res: unknown = element.scrollIntoView(options);
  if (res instanceof Promise) return res.then(() => undefined);
  if (typeof window === "undefined") return Promise.resolve();
  return new Promise<void>((resolve) => {
    const ac = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const finish = () => (clearTimeout(timer), ac.abort(), resolve());
    const arm = () => (clearTimeout(timer), (timer = setTimeout(finish, 100)));
    window.addEventListener("scrollend", finish, { once: true, signal: ac.signal });
    window.addEventListener("scroll", arm, { passive: true, signal: ac.signal });
    arm();
  });
}
