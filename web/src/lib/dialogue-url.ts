import type * as G from "@/generated/types";
import { formatMessage, type Messages } from "@/lib/i18n.svelte.ts";
import type { Channel, Locale } from "@/lib/search-url.ts";
import * as u from "@/lib/url.ts";
import { findDuplicates } from "@/lib/utils.ts";

export { encodePathSegment } from "@/lib/url.ts";
export type CollectionKind = G.CollectionSummary["kind"];
export type QuestFamily = NonNullable<G.CollectionSummary["quest_family"]>;
export type DialogueModeSub = "homeworld" | "gcg" | "role_combat";
export type DialogueQuestsView = NonNullable<G.DialogueIndexQueryState["quests_view"]>;
export type DialogueChangeFilter = NonNullable<G.DialogueIndexQueryState["change"]>;
export type DialogueChangelogSubView = G.DialogueChangelogQueryState["view"];
export type DialogueCollectionView = NonNullable<G.DialogueCollectionQueryState["view"]>;

type OptStr = string | null | undefined;
type CollUrlOpts = u.CommonUrlOpts &
  Readonly<{
    view?: DialogueCollectionView;
    changes?: boolean;
    speaker?: string | null;
    cue?: string | null;
    conv?: string | null;
    node?: number | null;
    radius?: number | null;
    page?: number | null;
    limit?: number | null;
    hash?: string | null;
  }>;

const MODE_SUBS = new Set<string>(["homeworld", "gcg", "role_combat"]);
const TAB_MAP: Partial<Record<CollectionKind, G.DialogueIndexQueryState["tab"]>> = {
  quest: "quests",
  anecdote: "anecdotes",
  activity_talk: "events",
  npc: "npc",
};
const parentTab = (k: CollectionKind): G.DialogueIndexQueryState["tab"] =>
  TAB_MAP[k] ?? (MODE_SUBS.has(k) ? "modes" : "pools");

export const stripCollectionConvPrefix = (cid: string, key: string) =>
  key.startsWith(`${cid}/`) ? key.slice(cid.length + 1) : key;
export const resolveFullConvKey = (cid: string, convParam: string | null) => {
  const c = u.nonEmpty(convParam);
  return !c ? null : c.startsWith(`${cid}/`) ? c : `${cid}/${c}`;
};

export const buildDialogueIndexUrl = (s: Partial<G.DialogueIndexQueryState>) =>
  u.buildQueryUrl("/dialogue", {
    ...u.commonQueryParams({ channel: s.channel, locale: s.locale }),
    tab: s.tab && s.tab !== "chapters" ? s.tab : undefined,
    sub: s.tab === "modes" && s.sub && MODE_SUBS.has(s.sub) ? s.sub : undefined,
    view: s.tab === "quests" && s.quests_view === "series" ? "series" : undefined,
    family: s.quest_family || undefined,
    style: s.chapter_style || undefined,
    arc: s.arc || undefined,
    q: u.nonEmpty(s.q),
    change: s.change && s.change !== "all" ? s.change : undefined,
    ...u.pageParams(
      s.page,
      s.limit,
      50,
      s.tab === "npc" || (s.tab === "quests" && s.quests_view !== "series"),
    ),
  });

const entityUrl =
  <T extends string | number>(seg: string, enc = false) =>
  (id: T, locale: Locale = "CHS", channel: Channel = "REL") =>
    u.buildQueryUrl(
      `/dialogue/${seg}/${enc ? u.encodePathSegment(String(id)) : id}`,
      u.commonQueryParams({ channel, locale }),
    );
export const buildDialogueChapterUrl = entityUrl<number>("chapters");
export const buildDialogueSeriesUrl = entityUrl<number>("series");
export const buildDialogueActivityUrl = entityUrl<number>("activities");
export const buildDialogueTagUrl = entityUrl<string>("tags", true);

export function buildDialogueCollectionUrl(cid: string, o: CollUrlOpts = {}): string {
  const [hasNode, conv] = [o.node != null, u.nonEmpty(o.conv)];
  return u.buildQueryUrl(
    `/dialogue/collections/${u.encodePathSegment(cid)}`,
    {
      ...u.commonQueryParams(o),
      view: o.view === "redacted" ? "redacted" : undefined,
      changes: Boolean(o.changes),
      speaker: u.nonEmpty(o.speaker),
      cue: u.nonEmpty(o.cue),
      conv: conv ? stripCollectionConvPrefix(cid, conv) : undefined,
      node: hasNode ? o.node : undefined,
      radius: hasNode && o.radius != null && o.radius !== 25 ? o.radius : undefined,
      ...u.pageParams(o.page, o.limit, 50, !hasNode),
    },
    o.hash,
  );
}
export const buildDialogueConversationUrl = (
  convKey: string,
  o: u.CommonUrlOpts & { readonly hash?: string | null } = {},
) =>
  u.buildQueryUrl(
    `/dialogue/conversations/${convKey.split("/").map(u.encodePathSegment).join("/")}`,
    u.commonQueryParams(o),
    o.hash,
  );
export const buildDialogueChangelogUrl = (s: Partial<G.DialogueChangelogQueryState>) => {
  const isQuest = !s.kind || s.kind === "quest";
  return u.buildQueryUrl("/changelog/dialogue", {
    ...u.commonQueryParams({ channel: s.channel, locale: s.locale }),
    view: s.view === "speakers" || s.view === "redacted_voice" ? s.view : undefined,
    kind: s.kind || undefined,
    family: isQuest ? s.quest_family || undefined : undefined,
    tag: isQuest ? s.quest_tag || undefined : undefined,
  });
};

export const buildDuplicateNodeRefKeys = (refs: readonly G.DialogueLineRef[]) =>
  findDuplicates(
    refs.flatMap((r) =>
      r.jump_kind === "collection" && r.dialog_node_id != null
        ? [`${r.collection_id}#${r.dialog_node_id}`]
        : [],
    ),
  );

export function buildDialogueRefUrl(
  ref: G.DialogueLineRef,
  o: u.CommonUrlOpts & Readonly<{ locale: Locale; textKey?: string; disambiguateConv?: boolean }>,
): string {
  const nodeHash = ref.dialog_node_id != null ? `node-${ref.dialog_node_id}` : null;
  if (ref.jump_kind === "conversation" && ref.conversation_key)
    return buildDialogueConversationUrl(ref.conversation_key, { ...o, hash: nodeHash });
  const isWin = ref.jump_kind === "window" && ref.dialog_node_id != null;
  const isSub = ref.source_kind === "subtitle" && ref.cutscene_id != null && Boolean(o.textKey);
  return buildDialogueCollectionUrl(ref.collection_id, {
    ...o,
    node: isWin ? ref.dialog_node_id : null,
    conv:
      !isWin && !isSub && ref.dialog_node_id != null && o.disambiguateConv
        ? ref.conversation_key
        : null,
    hash: isSub ? `subtitle-${ref.cutscene_id}-${o.textKey}` : nodeHash,
  });
}

const d = (m: Readonly<Record<string, string>>, k: string) => m[k];
export const getQuestTagLabel = (tag: string, t: Messages) => d(t.dialogue.questTags, tag) ?? tag;
export const getPoolLabel = (id: string, t: Messages) => d(t.dialogue.pools.labels, id) ?? id;
export const getPoolDescription = (id: string, t: Messages) =>
  d(t.dialogue.pools.descriptions, id) ?? null;
export const getChapterStyleLabel = (s: OptStr, t: Messages) =>
  !s ? t.dialogue.chapterStyles.all : (d(t.dialogue.chapterStyles, s) ?? s);
export const getKnownChapterStyleBadge = (s: OptStr, t: Messages) =>
  !s || s === "all" ? null : (d(t.dialogue.chapterStyles, s) ?? null);
export const getQuestFamilyLabel = (f: QuestFamily, t: Messages) => t.dialogue.families[f];
export const getCollectionKindLabel = (k: CollectionKind, t: Messages) =>
  t.dialogue.collectionKinds[k];
export const getParentTabForCollection = (_id: string, kind: CollectionKind) => {
  const tab = parentTab(kind);
  return { tab, sub: tab === "modes" ? (kind as DialogueModeSub) : null };
};
export const getCollectionDisplayTitle = (
  c: Pick<G.CollectionSummary, "collection_id" | "kind" | "title">,
  t: Messages,
) =>
  parentTab(c.kind) === "pools"
    ? getPoolLabel(c.collection_id, t)
    : (u.nonEmpty(c.title) ??
      formatMessage(t.dialogue.browse.untitledCollection, { id: c.collection_id }));
export const matchesDialogueChangeFilter = (
  status: "changed" | "new" | null | undefined,
  filter: DialogueChangeFilter,
) => filter === "all" || status === "new" || (filter === "changed" && status === "changed");

const anyPos = (...ns: (number | null | undefined)[]) => ns.some((n) => (n ?? 0) > 0);
export const hasCollectionChangelogUpdates = (d: G.CollectionDetail, includeSec = false) =>
  !d.is_new_in_changelog &&
  (anyPos(d.changelog_new_line_count, d.changelog_modified_line_count) ||
    (includeSec &&
      anyPos(d.secondary_changelog_new_line_count, d.secondary_changelog_modified_line_count)));
export const shouldResetPoolPageOnViewSwitch = (
  isBounded: boolean,
  changes: boolean,
  node: number | null,
) => !isBounded && changes && node === null;
export function resolvePoolEmptyState(
  o: Readonly<{
    visibleConversations: number;
    poolPage: Pick<
      G.PoolPageResponse,
      "total_conversations" | "changes_only" | "speaker_name"
    > | null;
    hasPoolWindow: boolean;
    changes: boolean;
    speaker?: string | null;
    page: number;
  }>,
): "non_empty" | "out_of_range" | "no_speaker_changes" | "no_speaker" | "no_changes" | "empty" {
  if (o.visibleConversations > 0) return "non_empty";
  if (!o.hasPoolWindow && (o.poolPage?.total_conversations ?? 0) > 0 && o.page > 1)
    return "out_of_range";
  const hasSpk = Boolean(o.speaker ?? o.poolPage?.speaker_name);
  if (hasSpk && o.changes && o.poolPage?.changes_only && o.poolPage.total_conversations === 0)
    return "no_speaker_changes";
  if (hasSpk && o.poolPage && o.poolPage.total_conversations === 0) return "no_speaker";
  if (o.changes && o.poolPage?.changes_only && o.poolPage.total_conversations === 0)
    return "no_changes";
  return "empty";
}
