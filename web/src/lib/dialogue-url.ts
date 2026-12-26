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
import {
  buildQueryUrl,
  commonQueryParams,
  encodePathSegment,
  nonEmpty,
  type CommonUrlOpts,
} from "@/lib/url.ts";

export { encodePathSegment };

export type CollectionKind = CollectionSummary["kind"];
export type QuestFamily = NonNullable<CollectionSummary["quest_family"]>;
export type DialogueTab = DialogueIndexQueryState["tab"];
export type DialogueModeSub = "homeworld" | "gcg" | "role_combat";
export type DialogueQuestsView = NonNullable<DialogueIndexQueryState["quests_view"]>;
export type DialogueChangeFilter = NonNullable<DialogueIndexQueryState["change"]>;
export type DialogueChangelogSubView = DialogueChangelogQueryState["view"];
export type DialogueCollectionView = NonNullable<DialogueCollectionQueryState["view"]>;

const PARENT_TAB_BY_KIND: Readonly<Record<CollectionKind, DialogueTab>> = {
  anecdote: "anecdotes",
  activity_talk: "events",
  homeworld: "modes",
  gcg: "modes",
  role_combat: "modes",
  npc: "npc",
  talk_type: "pools",
  global_dialog: "pools",
  reminder: "pools",
  quest: "quests",
};

export const stripCollectionConvPrefix = (collectionId: string, convKey: string): string =>
  convKey.startsWith(`${collectionId}/`) ? convKey.slice(collectionId.length + 1) : convKey;

export function resolveFullConvKey(collectionId: string, convParam: string | null): string | null {
  const cleaned = nonEmpty(convParam);
  if (!cleaned) return null;
  return cleaned.startsWith(`${collectionId}/`) ? cleaned : `${collectionId}/${cleaned}`;
}

export function buildDialogueIndexUrl(state: Partial<DialogueIndexQueryState>): string {
  const paginated =
    state.tab === "npc" || (state.tab === "quests" && state.quests_view !== "series");
  return buildQueryUrl("/dialogue", {
    ...commonQueryParams({ channel: state.channel, locale: state.locale }),
    tab: state.tab && state.tab !== "chapters" ? state.tab : undefined,
    sub:
      state.tab === "modes" &&
      (state.sub === "homeworld" || state.sub === "gcg" || state.sub === "role_combat")
        ? state.sub
        : undefined,
    view: state.tab === "quests" && state.quests_view === "series" ? "series" : undefined,
    family: state.quest_family || undefined,
    style: state.chapter_style || undefined,
    arc: state.arc || undefined,
    q: nonEmpty(state.q),
    change: state.change && state.change !== "all" ? state.change : undefined,
    page: paginated && state.page != null && state.page > 1 ? state.page : undefined,
    limit: paginated && state.limit != null && state.limit !== 50 ? state.limit : undefined,
  });
}

const entityUrl =
  <T extends string | number>(segment: string, encode = false) =>
  (id: T, locale: Locale = "CHS", channel: Channel = "REL"): string =>
    buildQueryUrl(
      `/dialogue/${segment}/${encode ? encodePathSegment(String(id)) : id}`,
      commonQueryParams({ channel, locale }),
    );

export const buildDialogueChapterUrl = entityUrl<number>("chapters");
export const buildDialogueSeriesUrl = entityUrl<number>("series");
export const buildDialogueActivityUrl = entityUrl<number>("activities");
export const buildDialogueTagUrl = entityUrl<string>("tags", true);

export function buildDialogueCollectionUrl(
  collectionId: string,
  options: CommonUrlOpts & {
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
  } = {},
): string {
  const hasNode = options.node != null;
  const conv = nonEmpty(options.conv);
  return buildQueryUrl(
    `/dialogue/collections/${encodePathSegment(collectionId)}`,
    {
      ...commonQueryParams(options),
      view: options.view === "redacted" ? "redacted" : undefined,
      changes: Boolean(options.changes),
      speaker: nonEmpty(options.speaker),
      cue: nonEmpty(options.cue),
      conv: conv ? stripCollectionConvPrefix(collectionId, conv) : undefined,
      node: hasNode ? options.node : undefined,
      radius:
        hasNode && options.radius != null && options.radius !== 25 ? options.radius : undefined,
      page: !hasNode && options.page != null && options.page > 1 ? options.page : undefined,
      limit: !hasNode && options.limit != null && options.limit !== 50 ? options.limit : undefined,
    },
    options.hash,
  );
}

export const buildDialogueConversationUrl = (
  conversationKey: string,
  options: CommonUrlOpts & { readonly hash?: string | null } = {},
): string =>
  buildQueryUrl(
    `/dialogue/conversations/${conversationKey.split("/").map(encodePathSegment).join("/")}`,
    commonQueryParams(options),
    options.hash,
  );

export const buildDialogueChangelogUrl = (state: Partial<DialogueChangelogQueryState>): string => {
  const isQuestScope = !state.kind || state.kind === "quest";
  return buildQueryUrl("/changelog/dialogue", {
    ...commonQueryParams({ channel: state.channel, locale: state.locale }),
    view: state.view === "speakers" || state.view === "redacted_voice" ? state.view : undefined,
    kind: state.kind || undefined,
    family: isQuestScope ? state.quest_family || undefined : undefined,
    tag: isQuestScope ? state.quest_tag || undefined : undefined,
  });
};

export function buildDuplicateNodeRefKeys(refs: readonly DialogueLineRef[]): ReadonlySet<string> {
  const counts = new Map<string, number>();
  for (const ref of refs) {
    if (ref.jump_kind !== "collection" || ref.dialog_node_id == null) continue;
    const key = `${ref.collection_id}#${ref.dialog_node_id}`;
    counts.set(key, (counts.get(key) ?? 0) + 1);
  }
  return new Set([...counts.entries()].filter(([, c]) => c > 1).map(([k]) => k));
}

export function buildDialogueRefUrl(
  ref: DialogueLineRef,
  options: CommonUrlOpts & {
    readonly locale: Locale;
    readonly textKey?: string;
    readonly disambiguateConv?: boolean;
  },
): string {
  const nodeHash = ref.dialog_node_id != null ? `node-${ref.dialog_node_id}` : null;
  if (ref.jump_kind === "conversation" && ref.conversation_key) {
    return buildDialogueConversationUrl(ref.conversation_key, { ...options, hash: nodeHash });
  }
  const isWindow = ref.jump_kind === "window" && ref.dialog_node_id != null;
  const isSubtitle =
    ref.source_kind === "subtitle" && ref.cutscene_id != null && Boolean(options.textKey);
  return buildDialogueCollectionUrl(ref.collection_id, {
    ...options,
    node: isWindow ? ref.dialog_node_id : null,
    conv:
      !isWindow && !isSubtitle && ref.dialog_node_id != null && options.disambiguateConv
        ? ref.conversation_key
        : null,
    hash: isSubtitle ? `subtitle-${ref.cutscene_id}-${options.textKey}` : nodeHash,
  });
}

const dict = (d: Readonly<Record<string, string>>, k: string): string | undefined => d[k];
export const getQuestTagLabel = (tag: string, t: Messages): string =>
  dict(t.dialogue.questTags, tag) ?? tag;
export const getPoolLabel = (id: string, t: Messages): string =>
  dict(t.dialogue.pools.labels, id) ?? id;
export const getPoolDescription = (id: string, t: Messages): string | null =>
  dict(t.dialogue.pools.descriptions, id) ?? null;
export const getChapterStyleLabel = (style: string | null | undefined, t: Messages): string =>
  !style ? t.dialogue.chapterStyles.all : (dict(t.dialogue.chapterStyles, style) ?? style);
export const getKnownChapterStyleBadge = (
  style: string | null | undefined,
  t: Messages,
): string | null =>
  !style || style === "all" ? null : (dict(t.dialogue.chapterStyles, style) ?? null);
export const getQuestFamilyLabel = (family: QuestFamily, t: Messages): string =>
  t.dialogue.families[family];
export const getCollectionKindLabel = (kind: CollectionKind, t: Messages): string =>
  t.dialogue.collectionKinds[kind];
export const getParentTabForCollection = (_id: string, kind: CollectionKind) => {
  const tab = PARENT_TAB_BY_KIND[kind];
  return { tab, sub: tab === "modes" ? (kind as DialogueModeSub) : null };
};

export const getCollectionDisplayTitle = (
  c: Pick<CollectionSummary, "collection_id" | "kind" | "title">,
  t: Messages,
): string =>
  PARENT_TAB_BY_KIND[c.kind] === "pools"
    ? getPoolLabel(c.collection_id, t)
    : (nonEmpty(c.title) ??
      formatMessage(t.dialogue.browse.untitledCollection, { id: c.collection_id }));

export const matchesDialogueChangeFilter = (
  status: "changed" | "new" | null | undefined,
  filter: DialogueChangeFilter,
): boolean =>
  filter === "all" || status === "new" || (filter === "changed" && status === "changed");

export const hasCollectionChangelogUpdates = (
  d: CollectionDetail,
  includeSecondary = false,
): boolean =>
  !d.is_new_in_changelog &&
  ((d.changelog_new_line_count ?? 0) > 0 ||
    (d.changelog_modified_line_count ?? 0) > 0 ||
    (includeSecondary &&
      ((d.secondary_changelog_new_line_count ?? 0) > 0 ||
        (d.secondary_changelog_modified_line_count ?? 0) > 0)));

export const shouldResetPoolPageOnViewSwitch = (
  isBounded: boolean,
  changes: boolean,
  node: number | null,
): boolean => !isBounded && changes && node === null;

export function resolvePoolEmptyState(o: {
  readonly visibleConversations: number;
  readonly poolPage: Pick<PoolPageResponse, "total_conversations" | "changes_only"> | null;
  readonly hasPoolWindow: boolean;
  readonly changes: boolean;
  readonly page: number;
}): "non_empty" | "out_of_range" | "no_changes" | "empty" {
  if (o.visibleConversations > 0) return "non_empty";
  if (!o.hasPoolWindow && (o.poolPage?.total_conversations ?? 0) > 0 && o.page > 1) {
    return "out_of_range";
  }
  if (o.changes && o.poolPage?.changes_only && o.poolPage.total_conversations === 0) {
    return "no_changes";
  }
  return "empty";
}
