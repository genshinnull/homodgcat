import type {
  ActivitySummary,
  ChapterSummary,
  CollectionSearchHit,
  CollectionSummary,
  QuestSeriesSummary,
  QuestTagQuest,
  SpeakerSummary,
} from "@/generated/types";
import {
  buildDialogueActivityUrl,
  buildDialogueChapterUrl,
  buildDialogueCollectionUrl,
  buildDialogueSeriesUrl,
  getCollectionKindLabel,
  getPoolLabel,
  getQuestTagLabel,
  matchesDialogueChangeFilter,
  type DialogueChangeFilter,
  type DialogueModeSub,
} from "@/lib/dialogue-url.ts";
import { formatMessage, type Messages } from "@/lib/i18n.svelte.ts";
import type { Channel, Locale } from "@/lib/search-url.ts";

export const MAX_AUTOCOMPLETE_QUERY_CHARS = 128;
export const KNOWN_POOL_IDS: readonly string[] = [
  "talk_type:GADGET",
  "talk_type:FREE",
  "reminder",
  "global_dialog",
  "talk_type:NARRATOR",
  "talk_type:OTHER",
];

type PreparedQuery = ReturnType<typeof prepareFilterQuery>;
export type MappedCollectionHit = NonNullable<ReturnType<typeof mapCollectionHit>>;

const COLLECTION_PREFIXES = new Set<string>([
  "quest",
  "anecdote",
  "homeworld",
  "gcg",
  "role_combat",
  "npc",
]);

export const normalizeFilterText = (text: string): string =>
  text
    .normalize("NFKC")
    .normalize("NFD")
    .replace(/\p{Mn}+/gu, "")
    .toLowerCase()
    .replace(/\s+/g, " ")
    .trim();

const cleanPunct = (s: string, rep: string): string =>
  s
    .replace(/[\p{P}\p{S}]+/gu, rep)
    .replace(/\s+/g, " ")
    .trim();

export function prepareFilterQuery(raw: string) {
  const base = normalizeFilterText(raw);
  const m = /^([a-z_]+)\s*:\s*(\d+)$/.exec(base);
  const parsed = m?.[2] ? Number.parseInt(m[2], 10) : Number.NaN;
  return {
    raw,
    base,
    withoutPunct: cleanPunct(base, ""),
    spacedPunct: cleanPunct(base, " "),
    digitsOnly: /^\d+$/.test(base) ? base : null,
    prefixedId: m?.[1] && Number.isSafeInteger(parsed) ? { prefix: m[1], id: parsed } : null,
  };
}

const ensurePrepared = (q: string | PreparedQuery): PreparedQuery =>
  typeof q === "string" ? prepareFilterQuery(q) : q;

const matchRank = (candidate: string, q: PreparedQuery): 0 | 1 | 2 | null => {
  const base = normalizeFilterText(candidate);
  if (!base) return null;
  const forms: readonly (readonly [string, string])[] = [
    [base, q.base],
    [cleanPunct(base, ""), q.withoutPunct],
    [cleanPunct(base, " "), q.spacedPunct],
  ];
  return forms.some(([a, b]) => b && a === b)
    ? 0
    : forms.some(([a, b]) => b && a.startsWith(b))
      ? 1
      : forms.some(([a, b]) => b && a.includes(b))
        ? 2
        : null;
};

export function matchesNormalizedFields(
  fields: readonly (string | null | undefined)[],
  query: string | PreparedQuery,
): boolean {
  const q = ensurePrepared(query);
  if (!q.base) return true;
  const nonEmpty: string[] = [];
  for (const field of fields) {
    if (field?.trim()) {
      if (matchRank(field, q) !== null) return true;
      nonEmpty.push(field);
    }
  }
  return nonEmpty.length > 1 && matchRank(nonEmpty.join(" "), q) !== null;
}

function matchesId(
  prefix: string,
  id: number | null | undefined,
  collectionId: string | null | undefined,
  q: PreparedQuery,
): boolean {
  const colon = `${prefix}:`;
  if (q.prefixedId) {
    return (
      q.prefixedId.prefix === prefix &&
      (id === q.prefixedId.id || collectionId?.toLowerCase() === `${colon}${q.prefixedId.id}`)
    );
  }
  if (!q.digitsOnly) return false;
  if (id != null && String(id).includes(q.digitsOnly)) return true;
  if (!collectionId) return false;
  const low = collectionId.toLowerCase();
  return (low.startsWith(colon) ? low.slice(colon.length) : low).includes(q.digitsOnly);
}

const matchesEntity = (
  query: string | PreparedQuery,
  idHit: (q: PreparedQuery) => boolean,
  fields: readonly (string | null | undefined)[],
): boolean => {
  const q = ensurePrepared(query);
  return !q.base || idHit(q) || matchesNormalizedFields(fields, q);
};

export const matchesChapterQuery = (
  c: Pick<
    ChapterSummary,
    "chapter_id" | "num" | "title" | "image_title" | "quest_titles" | "series_ids"
  >,
  query: string | PreparedQuery,
): boolean =>
  matchesEntity(
    query,
    (q) =>
      matchesId("chapter", c.chapter_id, null, q) ||
      (c.series_ids ?? []).some((id) => matchesId("series", id, null, q)),
    [c.num, c.title, c.image_title, ...(c.quest_titles ?? [])],
  );

export const matchesQuestSeriesQuery = (
  s: Pick<QuestSeriesSummary, "series_id" | "title" | "quest_titles">,
  query: string | PreparedQuery,
): boolean =>
  matchesEntity(query, (q) => matchesId("series", s.series_id, null, q), [
    s.title,
    ...(s.quest_titles ?? []),
  ]);

export const matchesActivityQuery = (
  a: Pick<ActivitySummary, "activity_id" | "title">,
  query: string | PreparedQuery,
): boolean => matchesEntity(query, (q) => matchesId("activity", a.activity_id, null, q), [a.title]);

export const matchesAnecdoteQuery = (
  a: Pick<CollectionSummary, "collection_id" | "source_id" | "title">,
  query: string | PreparedQuery,
): boolean =>
  matchesEntity(query, (q) => matchesId("anecdote", a.source_id, a.collection_id, q), [a.title]);

export const matchesCollectionQuery = (
  it: Pick<CollectionSummary, "collection_id" | "kind" | "source_id" | "title">,
  query: string | PreparedQuery,
): boolean =>
  matchesEntity(
    query,
    (q) =>
      COLLECTION_PREFIXES.has(it.kind) && matchesId(it.kind, it.source_id, it.collection_id, q),
    [it.title, it.collection_id],
  );

export function filterModeCollections<
  T extends Pick<
    CollectionSummary,
    "collection_id" | "kind" | "source_id" | "title" | "changelog_status"
  >,
>(
  items: readonly T[],
  sub: DialogueModeSub | null,
  query: string | PreparedQuery,
  change: DialogueChangeFilter = "all",
): T[] {
  const q = ensurePrepared(query);
  return items.filter(
    (it) =>
      (sub === null || it.kind === sub) &&
      matchesCollectionQuery(it, q) &&
      matchesDialogueChangeFilter(it.changelog_status, change),
  );
}

export const matchesTagQuestQuery = (
  quest: Pick<
    QuestTagQuest,
    "quest_id" | "collection_id" | "title" | "chapter_num" | "chapter_title"
  >,
  query: string | PreparedQuery,
): boolean =>
  matchesEntity(query, (q) => matchesId("quest", quest.quest_id, quest.collection_id, q), [
    quest.title,
    quest.chapter_num,
    quest.chapter_title,
  ]);

export const countDialogueChanges = (
  items: readonly { readonly changelog_status?: "changed" | "new" | null }[],
) => {
  let [changed, added] = [0, 0];
  for (const it of items) {
    if (it.changelog_status === "new") [changed, added] = [changed + 1, added + 1];
    else if (it.changelog_status === "changed") changed += 1;
  }
  return { changed, new: added };
};

export const isPoolCollectionKind = (
  kind: CollectionSearchHit["collection_kind"] | CollectionSummary["kind"],
): boolean => kind === "talk_type" || kind === "global_dialog" || kind === "reminder";

export const isPoolCollectionId = (id: string): boolean =>
  id.startsWith("talk_type:") || id === "global_dialog" || id === "reminder";

export const isPoolCollectionHit = (
  item: Pick<CollectionSearchHit, "collection_kind" | "collection_id">,
): boolean =>
  isPoolCollectionKind(item.collection_kind) ||
  (item.collection_id != null && isPoolCollectionId(item.collection_id));

function rankQuickJump<T>(
  rawQuery: string,
  entries: readonly { readonly item: T; readonly candidates: readonly string[] }[],
): readonly T[] {
  const q = prepareFilterQuery(rawQuery);
  if (!q.base) return [];
  return entries
    .flatMap((e, i) => {
      const ranks = e.candidates
        .map((c) => matchRank(c, q))
        .filter((r): r is 0 | 1 | 2 => r !== null);
      return ranks.length ? [{ rank: Math.min(...ranks), i, item: e.item }] : [];
    })
    .toSorted((a, b) => a.rank - b.rank || a.i - b.i)
    .map((x) => x.item);
}

export const matchQuickJumpTags = (
  rawQuery: string,
  t: Messages,
  extraTags: readonly string[] = [],
) =>
  rankQuickJump(
    rawQuery,
    [...new Set([...Object.keys(t.dialogue.questTags), ...extraTags.filter(Boolean)])].map(
      (tag) => {
        const label = getQuestTagLabel(tag, t);
        return { item: { tag, label }, candidates: [label, tag] };
      },
    ),
  );

export const matchQuickJumpPools = (
  rawQuery: string,
  t: Messages,
  excludedIds?: ReadonlySet<string>,
) =>
  rankQuickJump(
    rawQuery,
    KNOWN_POOL_IDS.filter((id) => !excludedIds?.has(id)).map((collectionId) => {
      const label = getPoolLabel(collectionId, t);
      return {
        item: { collectionId, label },
        candidates: [label, collectionId, collectionId.replace(/^talk_type:/, "")],
      };
    }),
  );

export function formatSpeakerCountMeta(
  speaker: Pick<SpeakerSummary, "line_count" | "override_line_count" | "title_line_count">,
  t: Messages,
  formatNum: (value: number) => string,
  showZero = false,
): string {
  const [p, o, ti] = [
    speaker.line_count ?? 0,
    speaker.override_line_count ?? 0,
    speaker.title_line_count ?? 0,
  ];
  const f = t.search.filters;
  if (o === 0 && ti === 0) {
    return p > 0 || showZero ? formatMessage(f.speakerLines, { count: formatNum(p) }) : "";
  }
  const parts = (
    [
      [p, f.speakerSignalPrimary],
      [o, f.speakerSignalOverride],
      [ti, f.speakerSignalTitle],
    ] as const
  ).flatMap(([n, tpl]) => (n > 0 ? [formatMessage(tpl, { count: formatNum(n) })] : []));
  return parts.length
    ? parts.join(" · ")
    : showZero
      ? formatMessage(f.speakerLines, { count: formatNum(0) })
      : "";
}

export function mapCollectionHit(
  hit: CollectionSearchHit,
  t: Messages,
  options: { readonly channel?: Channel; readonly locale?: Locale } = {},
) {
  const { channel = "REL", locale = "CHS" } = options;
  const mk = (
    kind: "chapter" | "series" | "activity" | "pool" | "collection",
    targetId: string,
    rawLabel: string,
    fallback: string,
    href: string,
    meta: {
      metaPrefix?: string | null;
      metaDataTitle?: string | null;
      metaCode?: string | null;
    } = {},
  ) => ({
    kind,
    targetId,
    label: rawLabel || fallback,
    labelIsData: rawLabel.length > 0,
    metaPrefix: meta.metaPrefix ?? null,
    metaDataTitle: meta.metaDataTitle ?? null,
    metaCode: meta.metaCode ?? null,
    href,
  });
  const [kinds, browse] = [t.search.filters.matchKinds, t.dialogue.browse];
  const withFam = (base: string) => (hit.quest_family ? `${base} · ${hit.quest_family}` : base);

  if (hit.match_kind === "chapter" && hit.chapter_id != null) {
    return mk(
      "chapter",
      String(hit.chapter_id),
      [hit.num, hit.title].filter((p) => p?.trim()).join(" "),
      formatMessage(browse.untitledChapter, { id: hit.chapter_id }),
      buildDialogueChapterUrl(hit.chapter_id, locale, channel),
      { metaPrefix: withFam(kinds.chapter) },
    );
  }
  if (hit.match_kind === "series" && hit.series_id != null) {
    return mk(
      "series",
      String(hit.series_id),
      hit.title?.trim() ?? "",
      formatMessage(browse.untitledSeries, { id: hit.series_id }),
      buildDialogueSeriesUrl(hit.series_id, locale, channel),
      { metaPrefix: withFam(kinds.series), metaCode: `series:${hit.series_id}` },
    );
  }
  if (hit.match_kind === "activity" && hit.activity_id != null) {
    return mk(
      "activity",
      String(hit.activity_id),
      hit.title?.trim() ?? "",
      formatMessage(browse.untitledActivity, { id: hit.activity_id }),
      buildDialogueActivityUrl(hit.activity_id, locale, channel),
      { metaPrefix: kinds.activity },
    );
  }
  const targetId = hit.collection_id ?? hit.direct_collection_id ?? null;
  if (targetId === null) return null;
  const href = buildDialogueCollectionUrl(targetId, { channel, locale });
  if (isPoolCollectionHit(hit)) {
    return mk("pool", targetId, "", getPoolLabel(targetId, t), href, { metaCode: targetId });
  }
  const metaPrefix =
    hit.quest_family ??
    (hit.collection_kind ? getCollectionKindLabel(hit.collection_kind, t) : null);
  const metaDataTitle = hit.parent_title?.trim() || null;
  return mk(
    "collection",
    targetId,
    hit.title?.trim() ?? "",
    formatMessage(browse.untitledCollection, { id: targetId }),
    href,
    { metaPrefix, metaDataTitle, metaCode: !metaPrefix && !metaDataTitle ? targetId : null },
  );
}
