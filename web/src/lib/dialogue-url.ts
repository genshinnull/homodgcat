import type {
  CollectionDetail,
  CollectionSummary,
  DialogueChangelogQueryState,
  DialogueCollectionQueryState,
  DialogueIndexQueryState,
  DialogueLineRef,
  PoolPageResponse,
} from "@/generated/types";
import { formatMessage, type Messages } from "@/lib/i18n.svelte.ts";
import type { Channel, Locale } from "@/lib/search-url.ts";

export type CollectionKind = CollectionSummary["kind"];
export type QuestFamily = NonNullable<CollectionSummary["quest_family"]>;
export type DialogueTab = DialogueIndexQueryState["tab"];
export type DialogueModeSub = "homeworld" | "gcg" | "role_combat";
export type DialogueQuestsView = NonNullable<DialogueIndexQueryState["quests_view"]>;
export type DialogueChangeFilter = NonNullable<DialogueIndexQueryState["change"]>;
export type DialogueChangelogSubView = DialogueChangelogQueryState["view"];
export type DialogueCollectionView = NonNullable<DialogueCollectionQueryState["view"]>;

export interface CollectionParentTab {
  readonly tab: DialogueTab;
  readonly sub: DialogueModeSub | null;
}

const DEFAULT_DIALOGUE_PAGE_SIZE = 50;
const DEFAULT_POOL_RADIUS = 25;

export function stripCollectionConvPrefix(collectionId: string, convKey: string): string {
  const prefix = `${collectionId}/`;
  return convKey.startsWith(prefix) ? convKey.slice(prefix.length) : convKey;
}

export function resolveFullConvKey(collectionId: string, convParam: string | null): string | null {
  if (convParam === null || convParam.trim().length === 0) {
    return null;
  }
  const cleaned = convParam.trim();
  const prefix = `${collectionId}/`;
  return cleaned.startsWith(prefix) ? cleaned : `${prefix}${cleaned}`;
}

interface CommonDialogueUrlParams {
  readonly channel?: Channel;
  readonly locale?: Locale;
  readonly secondaryLocale?: Locale | null;
}

function appendCommonParams(params: URLSearchParams, options: CommonDialogueUrlParams): void {
  if (options.channel === "BETA") {
    params.set("channel", "BETA");
  }
  if (options.locale === "EN") {
    params.set("locale", "EN");
  }
  if (options.secondaryLocale !== undefined && options.secondaryLocale !== null) {
    params.set("secondary", "1");
  }
}

export function buildDialogueIndexUrl(state: Partial<DialogueIndexQueryState>): string {
  const params = new URLSearchParams();
  appendCommonParams(params, { channel: state.channel, locale: state.locale });
  if (state.tab !== undefined && state.tab !== "chapters") {
    params.set("tab", state.tab);
  }
  if (
    state.tab === "modes" &&
    (state.sub === "homeworld" || state.sub === "gcg" || state.sub === "role_combat")
  ) {
    params.set("sub", state.sub);
  }
  if (state.tab === "quests" && state.quests_view === "series") {
    params.set("view", "series");
  }
  if (state.quest_family) {
    params.set("family", state.quest_family);
  }
  if (state.chapter_style) {
    params.set("style", state.chapter_style);
  }
  if (state.arc) {
    params.set("arc", state.arc);
  }
  if (state.q && state.q.trim().length > 0) {
    params.set("q", state.q.trim());
  }
  if (state.change && state.change !== "all") {
    params.set("change", state.change);
  }
  const isPaginatedTab =
    state.tab === "npc" || (state.tab === "quests" && state.quests_view !== "series");
  if (isPaginatedTab && state.page !== undefined && state.page > 1) {
    params.set("page", String(state.page));
  }
  if (isPaginatedTab && state.limit !== undefined && state.limit !== DEFAULT_DIALOGUE_PAGE_SIZE) {
    params.set("limit", String(state.limit));
  }
  const qs = params.toString();
  return qs ? `/dialogue?${qs}` : "/dialogue";
}

export function buildDialogueChapterUrl(
  chapterId: number,
  locale: Locale = "CHS",
  channel: Channel = "REL",
): string {
  const params = new URLSearchParams();
  appendCommonParams(params, { channel, locale });
  const qs = params.toString();
  const base = `/dialogue/chapters/${chapterId}`;
  return qs ? `${base}?${qs}` : base;
}

export function buildDialogueSeriesUrl(
  seriesId: number,
  locale: Locale = "CHS",
  channel: Channel = "REL",
): string {
  const params = new URLSearchParams();
  appendCommonParams(params, { channel, locale });
  const qs = params.toString();
  const base = `/dialogue/series/${seriesId}`;
  return qs ? `${base}?${qs}` : base;
}

export function buildDialogueActivityUrl(
  activityId: number,
  locale: Locale = "CHS",
  channel: Channel = "REL",
): string {
  const params = new URLSearchParams();
  appendCommonParams(params, { channel, locale });
  const qs = params.toString();
  const base = `/dialogue/activities/${activityId}`;
  return qs ? `${base}?${qs}` : base;
}

export function encodePathSegment(segment: string): string {
  return encodeURIComponent(segment).replaceAll("%3A", ":");
}

export function buildDialogueTagUrl(
  tag: string,
  locale: Locale = "CHS",
  channel: Channel = "REL",
): string {
  const params = new URLSearchParams();
  appendCommonParams(params, { channel, locale });
  const qs = params.toString();
  const base = `/dialogue/tags/${encodePathSegment(tag)}`;
  return qs ? `${base}?${qs}` : base;
}

interface CollectionUrlOptions {
  readonly channel?: Channel;
  readonly locale?: Locale;
  readonly secondaryLocale?: Locale | null;
  readonly view?: DialogueCollectionView;
  readonly changes?: boolean;
  readonly speaker?: string | null;
  readonly cue?: string | null;
  readonly conv?: string | null;
  readonly node?: number | null;
  readonly radius?: number | null;
  readonly page?: number | null;
  readonly limit?: number | null;
  readonly hash?: string | null;
}

export function buildDialogueCollectionUrl(
  collectionId: string,
  options: CollectionUrlOptions = {},
): string {
  const params = new URLSearchParams();
  appendCommonParams(params, options);
  if (options.view === "redacted") {
    params.set("view", "redacted");
  }
  if (options.changes) {
    params.set("changes", "1");
  }
  if (options.speaker && options.speaker.trim().length > 0) {
    params.set("speaker", options.speaker.trim());
  }
  if (options.cue && options.cue.trim().length > 0) {
    params.set("cue", options.cue.trim());
  }
  if (options.conv && options.conv.trim().length > 0) {
    params.set("conv", stripCollectionConvPrefix(collectionId, options.conv.trim()));
  }
  if (options.node !== undefined && options.node !== null) {
    params.set("node", String(options.node));
    if (
      options.radius !== undefined &&
      options.radius !== null &&
      options.radius !== DEFAULT_POOL_RADIUS
    ) {
      params.set("radius", String(options.radius));
    }
  } else {
    if (options.page !== undefined && options.page !== null && options.page > 1) {
      params.set("page", String(options.page));
    }
    if (
      options.limit !== undefined &&
      options.limit !== null &&
      options.limit !== DEFAULT_DIALOGUE_PAGE_SIZE
    ) {
      params.set("limit", String(options.limit));
    }
  }
  const base = `/dialogue/collections/${encodePathSegment(collectionId)}`;
  const qs = params.toString();
  const hash = options.hash ? `#${options.hash.replace(/^#/, "")}` : "";
  return `${base}${qs ? `?${qs}` : ""}${hash}`;
}

interface ConversationUrlOptions {
  readonly channel?: Channel;
  readonly locale?: Locale;
  readonly secondaryLocale?: Locale | null;
  readonly hash?: string | null;
}

export function buildDialogueConversationUrl(
  conversationKey: string,
  options: ConversationUrlOptions = {},
): string {
  const encodedPath = conversationKey
    .split("/")
    .map((segment) => encodePathSegment(segment))
    .join("/");
  const params = new URLSearchParams();
  appendCommonParams(params, options);
  const qs = params.toString();
  const hash = options.hash ? `#${options.hash.replace(/^#/, "")}` : "";
  return `/dialogue/conversations/${encodedPath}${qs ? `?${qs}` : ""}${hash}`;
}

export function buildDialogueChangelogUrl(state: Partial<DialogueChangelogQueryState>): string {
  const params = new URLSearchParams();
  appendCommonParams(params, { channel: state.channel, locale: state.locale });
  if (state.view === "speakers" || state.view === "redacted_voice") {
    params.set("view", state.view);
  }
  if (state.kind) {
    params.set("kind", state.kind);
  }
  if (state.quest_family && (!state.kind || state.kind === "quest")) {
    params.set("family", state.quest_family);
  }
  if (state.quest_tag && (!state.kind || state.kind === "quest")) {
    params.set("tag", state.quest_tag);
  }
  const qs = params.toString();
  return qs ? `/changelog/dialogue?${qs}` : "/changelog/dialogue";
}

export function buildDuplicateNodeRefKeys(refs: readonly DialogueLineRef[]): ReadonlySet<string> {
  const counts = new Map<string, number>();
  for (const ref of refs) {
    if (
      ref.jump_kind !== "collection" ||
      ref.dialog_node_id === null ||
      ref.dialog_node_id === undefined
    ) {
      continue;
    }
    const key = `${ref.collection_id}#${ref.dialog_node_id}`;
    counts.set(key, (counts.get(key) ?? 0) + 1);
  }
  const duplicates = new Set<string>();
  for (const [key, count] of counts) {
    if (count > 1) {
      duplicates.add(key);
    }
  }
  return duplicates;
}

interface DialogueRefUrlOptions {
  readonly channel?: Channel;
  readonly locale: Locale;
  readonly secondaryLocale?: Locale | null;
  readonly textKey?: string;
  readonly disambiguateConv?: boolean;
}

export function buildDialogueRefUrl(ref: DialogueLineRef, options: DialogueRefUrlOptions): string {
  const { channel, locale, secondaryLocale = null, textKey, disambiguateConv = false } = options;

  if (ref.jump_kind === "conversation" && ref.conversation_key) {
    return buildDialogueConversationUrl(ref.conversation_key, {
      channel,
      locale,
      secondaryLocale,
      hash:
        ref.dialog_node_id !== null && ref.dialog_node_id !== undefined
          ? `node-${ref.dialog_node_id}`
          : null,
    });
  }

  if (
    ref.jump_kind === "window" &&
    ref.dialog_node_id !== null &&
    ref.dialog_node_id !== undefined
  ) {
    return buildDialogueCollectionUrl(ref.collection_id, {
      channel,
      locale,
      secondaryLocale,
      node: ref.dialog_node_id,
      hash: `node-${ref.dialog_node_id}`,
    });
  }

  if (
    ref.source_kind === "subtitle" &&
    ref.cutscene_id !== null &&
    ref.cutscene_id !== undefined &&
    textKey
  ) {
    return buildDialogueCollectionUrl(ref.collection_id, {
      channel,
      locale,
      secondaryLocale,
      hash: `subtitle-${ref.cutscene_id}-${textKey}`,
    });
  }

  if (ref.dialog_node_id !== null && ref.dialog_node_id !== undefined) {
    return buildDialogueCollectionUrl(ref.collection_id, {
      channel,
      locale,
      secondaryLocale,
      conv: disambiguateConv && ref.conversation_key ? ref.conversation_key : null,
      hash: `node-${ref.dialog_node_id}`,
    });
  }

  return buildDialogueCollectionUrl(ref.collection_id, {
    channel,
    locale,
    secondaryLocale,
  });
}

export function getQuestTagLabel(tag: string, t: Messages): string {
  const lookup: Readonly<Record<string, string>> = t.dialogue.questTags;
  return lookup[tag] ?? tag;
}

export function getPoolLabel(collectionId: string, t: Messages): string {
  const lookup: Readonly<Record<string, string>> = t.dialogue.pools.labels;
  return lookup[collectionId] ?? collectionId;
}

export function getPoolDescription(collectionId: string, t: Messages): string | null {
  const lookup: Readonly<Record<string, string>> = t.dialogue.pools.descriptions;
  return lookup[collectionId] ?? null;
}

export function getChapterStyleLabel(style: string | null | undefined, t: Messages): string {
  if (!style) {
    return t.dialogue.chapterStyles.all;
  }
  const lookup: Readonly<Record<string, string>> = t.dialogue.chapterStyles;
  return lookup[style] ?? style;
}

export function getKnownChapterStyleBadge(
  style: string | null | undefined,
  t: Messages,
): string | null {
  if (!style || style === "all") {
    return null;
  }
  const lookup: Readonly<Record<string, string>> = t.dialogue.chapterStyles;
  return lookup[style] ?? null;
}

export function getQuestFamilyLabel(family: QuestFamily, t: Messages): string {
  return t.dialogue.families[family];
}

export function getCollectionKindLabel(kind: CollectionKind, t: Messages): string {
  return t.dialogue.collectionKinds[kind];
}

export function getParentTabForCollection(
  _collectionId: string,
  kind: CollectionKind,
): CollectionParentTab {
  switch (kind) {
    case "anecdote":
      return { tab: "anecdotes", sub: null };
    case "activity_talk":
      return { tab: "events", sub: null };
    case "homeworld":
      return { tab: "modes", sub: "homeworld" };
    case "gcg":
      return { tab: "modes", sub: "gcg" };
    case "role_combat":
      return { tab: "modes", sub: "role_combat" };
    case "npc":
      return { tab: "npc", sub: null };
    case "talk_type":
    case "global_dialog":
    case "reminder":
      return { tab: "pools", sub: null };
    case "quest":
      return { tab: "quests", sub: null };
  }
}

export function getCollectionDisplayTitle(
  collection: Pick<CollectionSummary, "collection_id" | "kind" | "title">,
  t: Messages,
): string {
  if (
    collection.kind === "talk_type" ||
    collection.kind === "global_dialog" ||
    collection.kind === "reminder"
  ) {
    return getPoolLabel(collection.collection_id, t);
  }
  if (collection.title && collection.title.trim().length > 0) {
    return collection.title.trim();
  }
  return formatMessage(t.dialogue.browse.untitledCollection, {
    id: collection.collection_id,
  });
}

export function matchesDialogueChangeFilter(
  status: "changed" | "new" | null | undefined,
  filter: DialogueChangeFilter,
): boolean {
  if (filter === "all") {
    return true;
  }
  if (filter === "new") {
    return status === "new";
  }
  return status === "changed" || status === "new";
}

export function hasCollectionChangelogUpdates(
  detail: CollectionDetail,
  includeSecondary = false,
): boolean {
  const secNew = includeSecondary ? (detail.secondary_changelog_new_line_count ?? 0) : 0;
  const secMod = includeSecondary ? (detail.secondary_changelog_modified_line_count ?? 0) : 0;
  return (
    !detail.is_new_in_changelog &&
    ((detail.changelog_new_line_count ?? 0) > 0 ||
      (detail.changelog_modified_line_count ?? 0) > 0 ||
      secNew > 0 ||
      secMod > 0)
  );
}

export function shouldResetPoolPageOnViewSwitch(
  isBounded: boolean,
  changes: boolean,
  node: number | null,
): boolean {
  return !isBounded && changes && node === null;
}

export type PoolEmptyState = "non_empty" | "out_of_range" | "no_changes" | "empty";

export function resolvePoolEmptyState(options: {
  readonly visibleConversations: number;
  readonly poolPage: Pick<PoolPageResponse, "total_conversations" | "changes_only"> | null;
  readonly hasPoolWindow: boolean;
  readonly changes: boolean;
  readonly page: number;
}): PoolEmptyState {
  if (options.visibleConversations > 0) {
    return "non_empty";
  }
  if (
    !options.hasPoolWindow &&
    options.poolPage !== null &&
    options.poolPage.total_conversations > 0 &&
    options.page > 1
  ) {
    return "out_of_range";
  }
  if (
    options.changes &&
    options.poolPage !== null &&
    Boolean(options.poolPage.changes_only) &&
    options.poolPage.total_conversations === 0
  ) {
    return "no_changes";
  }
  return "empty";
}
