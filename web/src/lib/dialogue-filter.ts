import type * as G from "@/generated/types";
import * as dlgUrl from "@/lib/dialogue-url.ts";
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

type Prepared = ReturnType<typeof prepareFilterQuery>;
type Q = string | Prepared;
type OptStr = string | null | undefined;
type Coll = Pick<G.CollectionSummary, "collection_id" | "kind" | "source_id" | "title">;
type Chapter = Pick<
  G.ChapterSummary,
  "chapter_id" | "num" | "title" | "image_title" | "quest_titles" | "series_ids"
>;
type Series = Pick<G.QuestSeriesSummary, "series_id" | "title" | "quest_titles">;
type Activity = Pick<G.ActivitySummary, "activity_id" | "title">;
type Anecdote = Pick<G.CollectionSummary, "collection_id" | "source_id" | "title">;
type TagQuest = Pick<
  G.QuestTagQuest,
  "quest_id" | "collection_id" | "title" | "chapter_num" | "chapter_title"
>;

const COLL_PREFIXES = new Set(["quest", "anecdote", "homeworld", "gcg", "role_combat", "npc"]);
const squish = (s: string) => s.replace(/\s+/g, " ").trim();
const cleanPunct = (s: string, rep: string) => squish(s.replace(/[\p{P}\p{S}]+/gu, rep));
export const normalizeFilterText = (t: string) =>
  squish(
    t
      .normalize("NFKC")
      .normalize("NFD")
      .replace(/\p{Mn}+/gu, "")
      .toLowerCase(),
  );

export function prepareFilterQuery(raw: string) {
  const base = normalizeFilterText(raw);
  const m = /^([a-z_]+)\s*:\s*(\d+)$/.exec(base);
  const id = m?.[2] ? Number.parseInt(m[2], 10) : Number.NaN;
  return {
    raw,
    base,
    withoutPunct: cleanPunct(base, ""),
    spacedPunct: cleanPunct(base, " "),
    digitsOnly: /^\d+$/.test(base) ? base : null,
    prefixedId: m?.[1] && Number.isSafeInteger(id) ? { prefix: m[1], id } : null,
  };
}

const prep = (q: Q): Prepared => (typeof q === "string" ? prepareFilterQuery(q) : q);
type NormCandidate = Readonly<{ base: string; withoutPunct: string; spacedPunct: string }>;
const toCandidate = (raw: string): NormCandidate | null => {
  const b = normalizeFilterText(raw);
  return b ? { base: b, withoutPunct: cleanPunct(b, ""), spacedPunct: cleanPunct(b, " ") } : null;
};
function matchCandidateRank(cand: NormCandidate, q: Prepared): 0 | 1 | 2 | null {
  const p = [
    [cand.base, q.base],
    [cand.withoutPunct, q.withoutPunct],
    [cand.spacedPunct, q.spacedPunct],
  ] as const;
  if (p.some(([a, x]) => x && a === x)) return 0;
  if (p.some(([a, x]) => x && a.startsWith(x))) return 1;
  return p.some(([a, x]) => x && a.includes(x)) ? 2 : null;
}
function matchRank(cand: string, q: Prepared): 0 | 1 | 2 | null {
  const c = toCandidate(cand);
  return c ? matchCandidateRank(c, q) : null;
}
function buildCandidates(fields: readonly OptStr[]): readonly NormCandidate[] {
  const vals = fields.filter((f): f is string => Boolean(f?.trim()));
  const out: NormCandidate[] = [];
  for (const v of vals) {
    const c = toCandidate(v);
    if (c) out.push(c);
  }
  if (vals.length > 1) {
    const joined = toCandidate(vals.join(" "));
    if (joined) out.push(joined);
  }
  return out;
}
const entityCandidateCache = new WeakMap<object, readonly NormCandidate[]>();
function getCachedCandidates(
  owner: object,
  getFields: () => readonly OptStr[],
): readonly NormCandidate[] {
  let cached = entityCandidateCache.get(owner);
  if (!cached) {
    cached = buildCandidates(getFields());
    entityCandidateCache.set(owner, cached);
  }
  return cached;
}

export function matchesNormalizedFields(fields: readonly OptStr[], query: Q): boolean {
  const q = prep(query);
  if (!q.base) return true;
  const vals = fields.filter((f): f is string => Boolean(f?.trim()));
  const hit = (s: string) => matchRank(s, q) !== null;
  return vals.some(hit) || (vals.length > 1 && hit(vals.join(" ")));
}

export type SearchCandidateIndex<T> = Readonly<{
  matches: (item: T, query: Q) => boolean;
  filter: (items: readonly T[], query: Q) => T[];
}>;
export function createNormalizedSearchIndex<T extends object>(
  getFields: (item: T) => readonly OptStr[],
  matchExtra?: (item: T, q: Prepared) => boolean,
): SearchCandidateIndex<T> {
  const cache = new WeakMap<T, readonly NormCandidate[]>();
  const get = (item: T) => {
    let cached = cache.get(item);
    if (!cached) {
      cached = buildCandidates(getFields(item));
      cache.set(item, cached);
    }
    return cached;
  };
  const matches = (item: T, query: Q): boolean => {
    const q = prep(query);
    if (!q.base) return true;
    if (matchExtra?.(item, q)) return true;
    return get(item).some((c) => matchCandidateRank(c, q) !== null);
  };
  return {
    matches,
    filter: (items, query) => {
      const q = prep(query);
      return !q.base ? [...items] : items.filter((item) => matches(item, q));
    },
  };
}

function matchesId(prefix: string, id: number | null | undefined, cid: OptStr, q: Prepared) {
  const colon = `${prefix}:`;
  if (q.prefixedId) {
    const pid = q.prefixedId;
    return pid.prefix === prefix && (id === pid.id || cid?.toLowerCase() === `${colon}${pid.id}`);
  }
  const d = q.digitsOnly;
  if (!d) return false;
  if (id != null && String(id).includes(d)) return true;
  const low = cid?.toLowerCase();
  return Boolean(low && (low.startsWith(colon) ? low.slice(colon.length) : low).includes(d));
}

const matchEnt = (
  owner: object,
  query: Q,
  idHit: (q: Prepared) => boolean,
  getFields: () => readonly OptStr[],
) => {
  const q = prep(query);
  return (
    !q.base ||
    idHit(q) ||
    getCachedCandidates(owner, getFields).some((c) => matchCandidateRank(c, q) !== null)
  );
};
export const matchesChapterQuery = (c: Chapter, q: Q) =>
  matchEnt(
    c,
    q,
    (p) =>
      matchesId("chapter", c.chapter_id, null, p) ||
      (c.series_ids ?? []).some((id) => matchesId("series", id, null, p)),
    () => [c.num, c.title, c.image_title, ...(c.quest_titles ?? [])],
  );
export const matchesQuestSeriesQuery = (s: Series, q: Q) =>
  matchEnt(
    s,
    q,
    (p) => matchesId("series", s.series_id, null, p),
    () => [s.title, ...(s.quest_titles ?? [])],
  );
export const matchesActivityQuery = (a: Activity, q: Q) =>
  matchEnt(
    a,
    q,
    (p) => matchesId("activity", a.activity_id, null, p),
    () => [a.title],
  );
export const matchesAnecdoteQuery = (a: Anecdote, q: Q) =>
  matchEnt(
    a,
    q,
    (p) => matchesId("anecdote", a.source_id, a.collection_id, p),
    () => [a.title],
  );
export const matchesCollectionQuery = (it: Coll, q: Q) =>
  matchEnt(
    it,
    q,
    (p) => COLL_PREFIXES.has(it.kind) && matchesId(it.kind, it.source_id, it.collection_id, p),
    () => [it.title, it.collection_id],
  );
export const matchesTagQuestQuery = (t: TagQuest, q: Q) =>
  matchEnt(
    t,
    q,
    (p) => matchesId("quest", t.quest_id, t.collection_id, p),
    () => [t.title, t.chapter_num, t.chapter_title],
  );
export function filterModeCollections<
  T extends Coll & Pick<G.CollectionSummary, "changelog_status">,
>(
  items: readonly T[],
  sub: dlgUrl.DialogueModeSub | null,
  query: Q,
  change: dlgUrl.DialogueChangeFilter = "all",
): T[] {
  const q = prep(query);
  return items.filter(
    (it) =>
      (sub === null || it.kind === sub) &&
      matchesCollectionQuery(it, q) &&
      dlgUrl.matchesDialogueChangeFilter(it.changelog_status, change),
  );
}
export const countDialogueChanges = (
  items: readonly { readonly changelog_status?: "changed" | "new" | null }[],
) => {
  const added = items.filter((i) => i.changelog_status === "new").length;
  return {
    changed: added + items.filter((i) => i.changelog_status === "changed").length,
    new: added,
  };
};
export const isPoolCollectionKind = (
  k: G.CollectionSearchHit["collection_kind"] | G.CollectionSummary["kind"],
) => k === "talk_type" || k === "global_dialog" || k === "reminder";
export const isPoolCollectionId = (id: string) =>
  id.startsWith("talk_type:") || id === "global_dialog" || id === "reminder";

function rankQuickJump<T>(raw: string, entries: readonly { item: T; cands: readonly string[] }[]) {
  const q = prepareFilterQuery(raw);
  if (!q.base) return [] as readonly T[];
  return entries
    .flatMap((e, i) => {
      const rs = e.cands.map((c) => matchRank(c, q)).filter((r): r is 0 | 1 | 2 => r !== null);
      return rs.length ? [{ r: Math.min(...rs), i, item: e.item }] : [];
    })
    .toSorted((a, b) => a.r - b.r || a.i - b.i)
    .map((x) => x.item) as readonly T[];
}
export const matchQuickJumpTags = (raw: string, t: Messages, extra: readonly string[] = []) => {
  const tags = [...new Set([...Object.keys(t.dialogue.questTags), ...extra.filter(Boolean)])];
  return rankQuickJump(
    raw,
    tags.map((tag) => {
      const label = dlgUrl.getQuestTagLabel(tag, t);
      return { item: { tag, label }, cands: [label, tag] };
    }),
  );
};
export const matchQuickJumpPools = (raw: string, t: Messages, excluded?: ReadonlySet<string>) => {
  const ids = KNOWN_POOL_IDS.filter((id) => !excluded?.has(id));
  return rankQuickJump(
    raw,
    ids.map((collectionId) => {
      const label = dlgUrl.getPoolLabel(collectionId, t);
      return {
        item: { collectionId, label },
        cands: [label, collectionId, collectionId.replace(/^talk_type:/, "")],
      };
    }),
  );
};

export function formatSpeakerCountMeta(
  s: Pick<G.SpeakerSummary, "line_count" | "override_line_count" | "title_line_count">,
  t: Messages,
  fmt: (v: number) => string,
  showZero = false,
): string {
  const [p, o, ti] = [s.line_count ?? 0, s.override_line_count ?? 0, s.title_line_count ?? 0];
  const f = t.search.filters;
  const c = (tpl: string, n: number) => formatMessage(tpl, { count: fmt(n) });
  if (!o && !ti) return p > 0 || showZero ? c(f.speakerLines, p) : "";
  const sigs = [
    [p, f.speakerSignalPrimary],
    [o, f.speakerSignalOverride],
    [ti, f.speakerSignalTitle],
  ] as const;
  return (
    sigs.flatMap(([n, tpl]) => (n > 0 ? [c(tpl, n)] : [])).join(" · ") ||
    (showZero ? c(f.speakerLines, 0) : "")
  );
}

export function mapCollectionHit(
  hit: G.CollectionSearchHit,
  t: Messages,
  opts: Readonly<{ channel?: Channel; locale?: Locale }> = {},
) {
  const [ch, loc] = [opts.channel ?? "REL", opts.locale ?? "CHS"];
  const [{ matchKinds: kinds }, { browse }] = [t.search.filters, t.dialogue];
  const fam = (b: string) => (hit.quest_family ? `${b} · ${hit.quest_family}` : b);
  const fmt = (tpl: string, id: string | number) => formatMessage(tpl, { id });
  let raw = hit.title?.trim() ?? "";
  let kind: "chapter" | "series" | "activity" | "pool" | "collection";
  let targetId: string, fb: string, href: string;
  let metaPrefix: string | null = null,
    metaDataTitle: string | null = null,
    metaCode: string | null = null;
  if (hit.match_kind === "chapter" && hit.chapter_id != null) {
    const cid = hit.chapter_id;
    [kind, targetId, fb] = ["chapter", String(cid), fmt(browse.untitledChapter, cid)];
    raw = [hit.num, hit.title].filter((p) => p?.trim()).join(" ");
    [href, metaPrefix] = [dlgUrl.buildDialogueChapterUrl(cid, loc, ch), fam(kinds.chapter)];
  } else if (hit.match_kind === "series" && hit.series_id != null) {
    const sid = hit.series_id;
    [kind, targetId, fb] = ["series", String(sid), fmt(browse.untitledSeries, sid)];
    [href, metaPrefix, metaCode] = [
      dlgUrl.buildDialogueSeriesUrl(sid, loc, ch),
      fam(kinds.series),
      `series:${sid}`,
    ];
  } else if (hit.match_kind === "activity" && hit.activity_id != null) {
    const aid = hit.activity_id;
    [kind, targetId, fb] = ["activity", String(aid), fmt(browse.untitledActivity, aid)];
    [href, metaPrefix] = [dlgUrl.buildDialogueActivityUrl(aid, loc, ch), kinds.activity];
  } else {
    const id = hit.collection_id ?? hit.direct_collection_id ?? null;
    if (id === null) return null;
    [targetId, href] = [id, dlgUrl.buildDialogueCollectionUrl(id, { channel: ch, locale: loc })];
    if (
      isPoolCollectionKind(hit.collection_kind) ||
      (hit.collection_id != null && isPoolCollectionId(hit.collection_id))
    ) {
      [kind, raw, fb, metaCode] = ["pool", "", dlgUrl.getPoolLabel(id, t), id];
    } else {
      [kind, fb] = ["collection", fmt(browse.untitledCollection, id)];
      metaPrefix =
        hit.quest_family ??
        (hit.collection_kind ? dlgUrl.getCollectionKindLabel(hit.collection_kind, t) : null);
      metaDataTitle = hit.parent_title?.trim() || null;
      metaCode = !metaPrefix && !metaDataTitle ? id : null;
    }
  }
  return {
    kind,
    targetId,
    label: raw || fb,
    labelIsData: raw.length > 0,
    metaPrefix,
    metaDataTitle,
    metaCode,
    href,
  };
}
