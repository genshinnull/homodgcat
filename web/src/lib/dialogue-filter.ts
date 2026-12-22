import type {
  ActivitySummary,
  ChapterSummary,
  CollectionSearchHit,
  CollectionSummary,
  QuestSeriesSummary,
  QuestTagQuest,
} from "@/generated/types";
import {
  getPoolLabel,
  getQuestTagLabel,
  matchesDialogueChangeFilter,
  type DialogueChangeFilter,
  type DialogueModeSub,
} from "@/lib/dialogue-url.ts";
import type { Messages } from "@/lib/i18n.svelte.ts";

export const MAX_AUTOCOMPLETE_QUERY_CHARS = 128;

export const KNOWN_POOL_IDS: readonly string[] = [
  "talk_type:GADGET",
  "talk_type:FREE",
  "reminder",
  "global_dialog",
  "talk_type:NARRATOR",
  "talk_type:OTHER",
];

export type DialogueIdPrefix =
  | "chapter"
  | "series"
  | "activity"
  | "anecdote"
  | "quest"
  | "npc"
  | "homeworld"
  | "gcg"
  | "role_combat";

export interface PreparedFilterQuery {
  readonly raw: string;
  readonly base: string;
  readonly withoutPunct: string;
  readonly spacedPunct: string;
  readonly digitsOnly: string | null;
  readonly prefixedId: { readonly prefix: string; readonly id: number } | null;
}

export interface QuickJumpTagMatch {
  readonly tag: string;
  readonly label: string;
}

export interface QuickJumpPoolMatch {
  readonly collectionId: string;
  readonly label: string;
}

export interface DialogueChangeCounts {
  readonly changed: number;
  readonly new: number;
}

const COMBINING_MARKS_RE = /\p{Mn}+/gu;
const PUNCT_SYMBOL_RE = /[\p{P}\p{S}]+/gu;
const WHITESPACE_RE = /\s+/g;
const PREFIXED_ID_RE = /^([a-z_]+)\s*:\s*(\d+)$/;
const DIGITS_ONLY_RE = /^\d+$/;

export function normalizeFilterText(text: string): string {
  return text
    .normalize("NFKC")
    .normalize("NFD")
    .replace(COMBINING_MARKS_RE, "")
    .toLowerCase()
    .replace(WHITESPACE_RE, " ")
    .trim();
}

function stripPunctuation(normalized: string): string {
  return normalized.replace(PUNCT_SYMBOL_RE, "").replace(WHITESPACE_RE, " ").trim();
}

function spacePunctuation(normalized: string): string {
  return normalized.replace(PUNCT_SYMBOL_RE, " ").replace(WHITESPACE_RE, " ").trim();
}

export function prepareFilterQuery(rawQuery: string): PreparedFilterQuery {
  const base = normalizeFilterText(rawQuery);
  const withoutPunct = stripPunctuation(base);
  const spacedPunct = spacePunctuation(base);
  const digitsOnly = DIGITS_ONLY_RE.test(base) ? base : null;
  let prefixedId: { readonly prefix: string; readonly id: number } | null = null;
  const match = PREFIXED_ID_RE.exec(base);
  if (match !== null) {
    const prefix = match[1];
    const digits = match[2];
    if (prefix !== undefined && digits !== undefined) {
      const parsed = Number.parseInt(digits, 10);
      if (Number.isSafeInteger(parsed)) {
        prefixedId = { prefix, id: parsed };
      }
    }
  }
  return {
    raw: rawQuery,
    base,
    withoutPunct,
    spacedPunct,
    digitsOnly,
    prefixedId,
  };
}

function ensurePrepared(query: string | PreparedFilterQuery): PreparedFilterQuery {
  return typeof query === "string" ? prepareFilterQuery(query) : query;
}

function normalizedCandidateMatches(candidate: string, query: PreparedFilterQuery): boolean {
  const base = normalizeFilterText(candidate);
  if (base.length === 0) {
    return false;
  }
  if (base.includes(query.base)) {
    return true;
  }
  if (query.withoutPunct.length > 0 && stripPunctuation(base).includes(query.withoutPunct)) {
    return true;
  }
  if (query.spacedPunct.length > 0 && spacePunctuation(base).includes(query.spacedPunct)) {
    return true;
  }
  return false;
}

export function matchesNormalizedFields(
  fields: readonly (string | null | undefined)[],
  query: string | PreparedFilterQuery,
): boolean {
  const prepared = ensurePrepared(query);
  if (prepared.base.length === 0) {
    return true;
  }
  const nonEmpty: string[] = [];
  for (const field of fields) {
    if (field !== null && field !== undefined && field.trim().length > 0) {
      if (normalizedCandidateMatches(field, prepared)) {
        return true;
      }
      nonEmpty.push(field);
    }
  }
  if (nonEmpty.length > 1) {
    return normalizedCandidateMatches(nonEmpty.join(" "), prepared);
  }
  return false;
}

export function matchesPrefixedOrNumericId(
  prefix: DialogueIdPrefix,
  id: number | null | undefined,
  collectionId: string | null | undefined,
  query: string | PreparedFilterQuery,
): boolean {
  const prepared = ensurePrepared(query);
  const expectedPrefixWithColon = `${prefix}:`;
  if (prepared.prefixedId !== null) {
    if (prepared.prefixedId.prefix !== prefix) {
      return false;
    }
    if (id !== null && id !== undefined && id === prepared.prefixedId.id) {
      return true;
    }
    if (
      collectionId !== null &&
      collectionId !== undefined &&
      collectionId.toLowerCase() === `${expectedPrefixWithColon}${prepared.prefixedId.id}`
    ) {
      return true;
    }
    return false;
  }
  if (prepared.digitsOnly !== null) {
    if (id !== null && id !== undefined && String(id).includes(prepared.digitsOnly)) {
      return true;
    }
    if (collectionId !== null && collectionId !== undefined) {
      const lowered = collectionId.toLowerCase();
      const body = lowered.startsWith(expectedPrefixWithColon)
        ? lowered.slice(expectedPrefixWithColon.length)
        : lowered;
      if (body.includes(prepared.digitsOnly)) {
        return true;
      }
    }
  }
  return false;
}

export function matchesChapterQuery(
  chapter: Pick<
    ChapterSummary,
    "chapter_id" | "num" | "title" | "image_title" | "quest_titles" | "series_ids"
  >,
  query: string | PreparedFilterQuery,
): boolean {
  const prepared = ensurePrepared(query);
  if (prepared.base.length === 0) {
    return true;
  }
  if (matchesPrefixedOrNumericId("chapter", chapter.chapter_id, null, prepared)) {
    return true;
  }
  for (const seriesId of chapter.series_ids ?? []) {
    if (matchesPrefixedOrNumericId("series", seriesId, null, prepared)) {
      return true;
    }
  }
  return matchesNormalizedFields(
    [chapter.num, chapter.title, chapter.image_title, ...(chapter.quest_titles ?? [])],
    prepared,
  );
}

export function matchesQuestSeriesQuery(
  series: Pick<QuestSeriesSummary, "series_id" | "title" | "quest_titles">,
  query: string | PreparedFilterQuery,
): boolean {
  const prepared = ensurePrepared(query);
  if (prepared.base.length === 0) {
    return true;
  }
  if (matchesPrefixedOrNumericId("series", series.series_id, null, prepared)) {
    return true;
  }
  return matchesNormalizedFields([series.title, ...(series.quest_titles ?? [])], prepared);
}

export function matchesActivityQuery(
  activity: Pick<ActivitySummary, "activity_id" | "title">,
  query: string | PreparedFilterQuery,
): boolean {
  const prepared = ensurePrepared(query);
  if (prepared.base.length === 0) {
    return true;
  }
  if (matchesPrefixedOrNumericId("activity", activity.activity_id, null, prepared)) {
    return true;
  }
  return matchesNormalizedFields([activity.title], prepared);
}

export function matchesAnecdoteQuery(
  anecdote: Pick<CollectionSummary, "collection_id" | "source_id" | "title">,
  query: string | PreparedFilterQuery,
): boolean {
  const prepared = ensurePrepared(query);
  if (prepared.base.length === 0) {
    return true;
  }
  if (
    matchesPrefixedOrNumericId("anecdote", anecdote.source_id, anecdote.collection_id, prepared)
  ) {
    return true;
  }
  return matchesNormalizedFields([anecdote.title], prepared);
}

export function matchesCollectionQuery(
  item: Pick<CollectionSummary, "collection_id" | "kind" | "source_id" | "title">,
  query: string | PreparedFilterQuery,
): boolean {
  const prepared = ensurePrepared(query);
  if (prepared.base.length === 0) {
    return true;
  }
  if (
    (item.kind === "quest" ||
      item.kind === "anecdote" ||
      item.kind === "homeworld" ||
      item.kind === "gcg" ||
      item.kind === "role_combat" ||
      item.kind === "npc") &&
    matchesPrefixedOrNumericId(item.kind, item.source_id, item.collection_id, prepared)
  ) {
    return true;
  }
  return matchesNormalizedFields([item.title, item.collection_id], prepared);
}

export function filterModeCollections<
  T extends Pick<
    CollectionSummary,
    "collection_id" | "kind" | "source_id" | "title" | "changelog_status"
  >,
>(
  items: readonly T[],
  sub: DialogueModeSub | null,
  query: string | PreparedFilterQuery,
  change: DialogueChangeFilter = "all",
): T[] {
  const prepared = ensurePrepared(query);
  return items.filter((item) => {
    if (sub !== null && item.kind !== sub) {
      return false;
    }
    if (!matchesCollectionQuery(item, prepared)) {
      return false;
    }
    return matchesDialogueChangeFilter(item.changelog_status, change);
  });
}

export function matchesTagQuestQuery(
  quest: Pick<
    QuestTagQuest,
    "quest_id" | "collection_id" | "title" | "chapter_num" | "chapter_title"
  >,
  query: string | PreparedFilterQuery,
): boolean {
  const prepared = ensurePrepared(query);
  if (prepared.base.length === 0) {
    return true;
  }
  if (matchesPrefixedOrNumericId("quest", quest.quest_id, quest.collection_id, prepared)) {
    return true;
  }
  return matchesNormalizedFields([quest.title, quest.chapter_num, quest.chapter_title], prepared);
}

export function countDialogueChanges(
  items: readonly { readonly changelog_status?: "changed" | "new" | null }[],
): DialogueChangeCounts {
  let changed = 0;
  let added = 0;
  for (const item of items) {
    if (item.changelog_status === "new") {
      changed += 1;
      added += 1;
    } else if (item.changelog_status === "changed") {
      changed += 1;
    }
  }
  return { changed, new: added };
}

export function isPoolCollectionKind(
  kind: CollectionSearchHit["collection_kind"] | CollectionSummary["kind"],
): boolean {
  return kind === "talk_type" || kind === "global_dialog" || kind === "reminder";
}

function matchRank(candidates: readonly string[], query: PreparedFilterQuery): number | null {
  let best: number | null = null;
  for (const rawCandidate of candidates) {
    const base = normalizeFilterText(rawCandidate);
    if (base.length === 0) {
      continue;
    }
    const noPunct = stripPunctuation(base);
    const spPunct = spacePunctuation(base);
    let rank: number | null = null;
    if (
      base === query.base ||
      (query.withoutPunct.length > 0 && noPunct === query.withoutPunct) ||
      (query.spacedPunct.length > 0 && spPunct === query.spacedPunct)
    ) {
      rank = 0;
    } else if (
      base.startsWith(query.base) ||
      (query.withoutPunct.length > 0 && noPunct.startsWith(query.withoutPunct)) ||
      (query.spacedPunct.length > 0 && spPunct.startsWith(query.spacedPunct))
    ) {
      rank = 1;
    } else if (
      base.includes(query.base) ||
      (query.withoutPunct.length > 0 && noPunct.includes(query.withoutPunct)) ||
      (query.spacedPunct.length > 0 && spPunct.includes(query.spacedPunct))
    ) {
      rank = 2;
    }
    if (rank !== null && (best === null || rank < best)) {
      best = rank;
    }
  }
  return best;
}

export function matchQuickJumpTags(
  rawQuery: string,
  t: Messages,
  extraTags: readonly string[] = [],
): readonly QuickJumpTagMatch[] {
  const prepared = prepareFilterQuery(rawQuery);
  if (prepared.base.length === 0) {
    return [];
  }
  const seen = new Set<string>();
  const allTags: string[] = [];
  for (const tag of Object.keys(t.dialogue.questTags)) {
    if (!seen.has(tag)) {
      seen.add(tag);
      allTags.push(tag);
    }
  }
  for (const tag of extraTags) {
    if (tag.length > 0 && !seen.has(tag)) {
      seen.add(tag);
      allTags.push(tag);
    }
  }
  const scored: Array<{
    readonly rank: number;
    readonly index: number;
    readonly item: QuickJumpTagMatch;
  }> = [];
  for (let i = 0; i < allTags.length; i += 1) {
    const tag = allTags[i]!;
    const label = getQuestTagLabel(tag, t);
    const rank = matchRank([label, tag], prepared);
    if (rank !== null) {
      scored.push({ rank, index: i, item: { tag, label } });
    }
  }
  scored.sort((a, b) => a.rank - b.rank || a.index - b.index);
  return scored.map((entry) => entry.item);
}

export function matchQuickJumpPools(
  rawQuery: string,
  t: Messages,
  excludedIds?: ReadonlySet<string>,
): readonly QuickJumpPoolMatch[] {
  const prepared = prepareFilterQuery(rawQuery);
  if (prepared.base.length === 0) {
    return [];
  }
  const scored: Array<{
    readonly rank: number;
    readonly index: number;
    readonly item: QuickJumpPoolMatch;
  }> = [];
  for (let i = 0; i < KNOWN_POOL_IDS.length; i += 1) {
    const collectionId = KNOWN_POOL_IDS[i]!;
    if (excludedIds?.has(collectionId)) {
      continue;
    }
    const label = getPoolLabel(collectionId, t);
    const suffix = collectionId.startsWith("talk_type:")
      ? collectionId.slice("talk_type:".length)
      : collectionId;
    const rank = matchRank([label, collectionId, suffix], prepared);
    if (rank !== null) {
      scored.push({ rank, index: i, item: { collectionId, label } });
    }
  }
  scored.sort((a, b) => a.rank - b.rank || a.index - b.index);
  return scored.map((entry) => entry.item);
}
