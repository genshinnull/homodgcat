import type { BundleInfo, SearchHit, TextSearchQueryState, VersionOption } from "@/generated/types";
import { buildQueryUrl, channelQuery, commonQueryParams, nonEmpty } from "@/lib/url.ts";

export type Channel = TextSearchQueryState["channel"];
export type Locale = TextSearchQueryState["locale"];
export type SearchMode = TextSearchQueryState["mode"];
export type TextSource = TextSearchQueryState["text_sources"][number];
export type RefKind = TextSearchQueryState["ref_kinds"][number];
export type SearchSort = NonNullable<TextSearchQueryState["sort"]>;
export type ChangelogFilter = NonNullable<TextSearchQueryState["changelog"]>;

const LOCALE_EXACT_ROUTES = new Set([
  "/text",
  "/excel",
  "/changelog",
  "/changelog/text",
  "/changelog/excel",
  "/changelog/dialogue",
]);

export const createDefaultSearchState = (
  overrides: Partial<TextSearchQueryState> = {},
): TextSearchQueryState => ({
  mode: "fuzzy",
  channel: "REL",
  locale: "CHS",
  secondary_locale: null,
  q: "",
  operator: "and",
  exact: null,
  case_sensitive: false,
  key: "",
  include_history: false,
  changelog: null,
  text_sources: [],
  ref_kinds: [],
  first_seen_kind: "value",
  first_seen_min: null,
  first_seen_max: null,
  speaker_name: null,
  talk_role_id: null,
  collection_id: null,
  chapter_id: null,
  activity_id: null,
  excel_filename: null,
  sort: null,
  page: 1,
  limit: 50,
  ...overrides,
});

export const channelHasDialogue = (
  bundle: Pick<BundleInfo, "has_rel_dialogue" | "has_beta_dialogue">,
  channel: Channel,
): boolean => (channel === "BETA" ? bundle.has_beta_dialogue : bundle.has_rel_dialogue);

export const hasDialogueFilters = (s: TextSearchQueryState): boolean =>
  (s.speaker_name ?? s.talk_role_id ?? s.collection_id ?? s.chapter_id ?? s.activity_id) !== null;

export const withClearedDialogueFilters = (s: TextSearchQueryState): TextSearchQueryState => ({
  ...s,
  speaker_name: null,
  talk_role_id: null,
  collection_id: null,
  chapter_id: null,
  activity_id: null,
  ref_kinds: s.ref_kinds.filter((rk) => rk !== "dialogue"),
});

export function switchTextSearchChannel(
  state: TextSearchQueryState,
  next: Channel,
  context: {
    readonly versions: readonly VersionOption[];
    readonly bundle: Pick<BundleInfo, "has_rel_dialogue" | "has_beta_dialogue">;
  },
): TextSearchQueryState {
  const betaLabels =
    next === "REL"
      ? new Set(context.versions.filter((v) => v.channel === "BETA").map((v) => v.label))
      : null;
  const dropBeta = (v: string | null) => (v !== null && betaLabels?.has(v) ? null : v);
  const nextState: TextSearchQueryState = {
    ...state,
    channel: next,
    page: 1,
    first_seen_min: dropBeta(state.first_seen_min),
    first_seen_max: dropBeta(state.first_seen_max),
  };
  return channelHasDialogue(context.bundle, next)
    ? nextState
    : withClearedDialogueFilters(nextState);
}

export const hasActiveQuery = (s: TextSearchQueryState): boolean =>
  s.mode === "fuzzy"
    ? Boolean(s.q.trim())
    : s.mode === "exact"
      ? s.exact !== null
      : Boolean(s.key.trim());

export const countActiveAdvancedFilters = (s: TextSearchQueryState): number =>
  s.mode === "key"
    ? Number(s.text_sources.length > 0)
    : Number(s.text_sources.length > 0) +
      Number(s.ref_kinds.length > 0) +
      Number((s.first_seen_min ?? s.first_seen_max) !== null) +
      Number((s.speaker_name ?? s.talk_role_id) !== null) +
      Number((s.collection_id ?? s.chapter_id ?? s.activity_id) !== null) +
      Number(s.excel_filename !== null);

const filterQueryParams = (s: TextSearchQueryState, trimStrings: boolean) => {
  const str = (v: string | null) => (trimStrings ? nonEmpty(v) : v);
  return {
    refs: s.ref_kinds.length ? s.ref_kinds.join(",") : undefined,
    fs_kind: s.first_seen_kind !== "value" ? s.first_seen_kind : undefined,
    fs_min: str(s.first_seen_min),
    fs_max: str(s.first_seen_max),
    speaker: str(s.speaker_name),
    role_id: str(s.talk_role_id),
    collection: str(s.collection_id),
    chapter: s.chapter_id,
    activity: s.activity_id,
    excel: str(s.excel_filename),
  };
};

export function buildTextSearchUrl(
  rawState: TextSearchQueryState,
  options: { readonly changelogMode?: boolean; readonly hasChannelDialogue?: boolean } = {},
): string {
  const changelogMode = options.changelogMode ?? false;
  const s = (options.hasChannelDialogue ?? true) ? rawState : withClearedDialogueFilters(rawState);
  const mode: SearchMode = changelogMode && s.mode === "key" ? "fuzzy" : s.mode;
  const hasFuzzy = mode === "fuzzy" && s.q.trim().length > 0;
  const hasExact = mode === "exact" && s.exact !== null;
  const notKey = mode !== "key";

  return buildQueryUrl(changelogMode ? "/changelog/text" : "/text", {
    ...commonQueryParams({
      channel: s.channel,
      locale: s.locale,
      secondaryLocale: s.secondary_locale,
    }),
    mode: mode !== "fuzzy" ? mode : undefined,
    q: hasFuzzy ? s.q : undefined,
    op: hasFuzzy && s.operator !== "and" ? s.operator : undefined,
    exact: hasExact ? JSON.stringify(s.exact) : undefined,
    cs: mode === "exact" && s.case_sensitive && s.locale === "EN",
    key: mode === "key" ? nonEmpty(s.key) : undefined,
    change: changelogMode && s.changelog && s.changelog !== "all" ? s.changelog : undefined,
    history: !changelogMode && s.include_history,
    sources: s.text_sources.length
      ? (notKey ? s.text_sources : s.text_sources.slice(0, 1)).join(",")
      : undefined,
    ...(notKey
      ? {
          ...filterQueryParams(s, true),
          sort: s.sort && !(s.sort === "relevance" && !hasFuzzy && !hasExact) ? s.sort : undefined,
          page: s.page > 1 ? s.page : undefined,
          limit: s.limit !== 50 ? s.limit : undefined,
        }
      : {}),
  });
}

export function buildChannelNavUrl(
  path: string,
  channel: Channel,
  locale?: Locale,
  options: { readonly allowBetaDialogue?: boolean } = {},
): string {
  const [pathname = path] = path.split("?", 2);
  const isDialogue = pathname.startsWith("/dialogue") || pathname === "/changelog/dialogue";
  const supportsLocale =
    LOCALE_EXACT_ROUTES.has(pathname) ||
    pathname.startsWith("/excel/") ||
    pathname.startsWith("/dialogue");
  return buildQueryUrl(path, {
    channel: !isDialogue || (options.allowBetaDialogue ?? true) ? channelQuery(channel) : undefined,
    locale: supportsLocale && locale === "EN" ? "EN" : undefined,
  });
}

export const buildHelperUrl = (
  path: string,
  params: Readonly<Record<string, string | number | undefined | null>>,
  shortSha: string,
): string => buildQueryUrl(path, { ...params, v: shortSha });

export function buildDocKeysHelperUrl(
  hit: SearchHit,
  state: TextSearchQueryState,
  shortSha: string,
  offset: number,
  limit = 100,
  hasChannelDialogue = true,
): string {
  const s = hasChannelDialogue ? state : withClearedDialogueFilters(state);
  const change = hit.change ?? null;
  return buildHelperUrl(
    "/_internal/text/doc-keys",
    {
      doc_id: hit.doc_id,
      channel: channelQuery(s.channel),
      locale: hit.locale,
      history: s.include_history && s.changelog === null ? "1" : undefined,
      change: s.changelog ?? undefined,
      change_kind: change?.kind,
      old_doc_id: change?.kind === "modified" ? change.old_doc_id : undefined,
      sources: s.text_sources.length ? s.text_sources.join(",") : undefined,
      ...filterQueryParams(s, false),
      limit,
      offset,
    },
    shortSha,
  );
}
