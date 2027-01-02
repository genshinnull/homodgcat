import type * as G from "@/generated/types";
import * as u from "@/lib/url.ts";

type State = G.TextSearchQueryState;
type DlgBundle = Pick<G.BundleInfo, "has_rel_dialogue" | "has_beta_dialogue">;
export type Channel = State["channel"];
export type Locale = State["locale"];
export type SearchMode = State["mode"];
export type TextScope = State["scope"];
export type TextSource = State["text_sources"][number];
export type RefKind = State["ref_kinds"][number];
export type SearchSort = NonNullable<State["sort"]>;
export type ChangelogFilter = NonNullable<State["changelog"]>;

const LOCALE_ROUTE_RE =
  /^\/(?:text|excel(?:\/|$)|dialogue|changelog(?:\/(?:text|excel|dialogue))?$)/;
const CLEARED_DIALOGUE = {
  speaker_name: null,
  talk_role_id: null,
  collection_id: null,
  chapter_id: null,
  activity_id: null,
} as const;

export const createDefaultSearchState = (overrides: Partial<State> = {}): State => ({
  mode: "fuzzy",
  channel: "REL",
  locale: "CHS",
  secondary_locale: null,
  q: "",
  operator: "and",
  exact: null,
  case_sensitive: false,
  key: "",
  scope: "latest",
  as_of_version: null,
  changelog: null,
  text_sources: [],
  ref_kinds: [],
  first_seen_kind: "value",
  first_seen_min: null,
  first_seen_max: null,
  last_seen_min: null,
  last_seen_max: null,
  ...CLEARED_DIALOGUE,
  excel_filename: null,
  sort: null,
  page: 1,
  limit: 50,
  ...overrides,
});

export const scopeSupportsLiveRefs = (scope: TextScope): boolean =>
  scope === "latest" || scope === "all";
export const scopeSupportsLastSeen = (scope: TextScope): boolean =>
  scope === "all" || scope === "removed";
export const channelHasDialogue = (bundle: DlgBundle, ch: Channel) =>
  ch === "BETA" ? bundle.has_beta_dialogue : bundle.has_rel_dialogue;
export const hasDialogueFilters = (s: State) =>
  (s.speaker_name ?? s.talk_role_id ?? s.collection_id ?? s.chapter_id ?? s.activity_id) !== null;
export const withClearedDialogueFilters = (s: State): State => ({
  ...s,
  ...CLEARED_DIALOGUE,
  ref_kinds: s.ref_kinds.filter((rk) => rk !== "dialogue"),
});
export const withClearedLiveRefFilters = (s: State): State => ({
  ...s,
  ...CLEARED_DIALOGUE,
  ref_kinds: [],
  excel_filename: null,
});
export function switchTextSearchChannel(
  state: State,
  next: Channel,
  ctx: Readonly<{ versions: readonly G.VersionOption[]; bundle: DlgBundle }>,
): State {
  const beta =
    next === "REL"
      ? new Set(ctx.versions.filter((v) => v.channel === "BETA").map((v) => v.label))
      : null;
  const drop = (v: string | null) => (v !== null && beta?.has(v) ? null : v);
  const nextAsOf = drop(state.as_of_version);
  const nextScope: TextScope =
    state.scope === "snapshot" && nextAsOf === null ? "latest" : state.scope;
  const nextState: State = {
    ...state,
    channel: next,
    page: 1,
    scope: nextScope,
    as_of_version: nextScope === "snapshot" ? nextAsOf : null,
    first_seen_min: drop(state.first_seen_min),
    first_seen_max: drop(state.first_seen_max),
    last_seen_min: drop(state.last_seen_min),
    last_seen_max: drop(state.last_seen_max),
  };
  return channelHasDialogue(ctx.bundle, next) ? nextState : withClearedDialogueFilters(nextState);
}
export const hasActiveQuery = (s: State) =>
  s.mode === "fuzzy"
    ? Boolean(s.q.trim())
    : s.mode === "exact"
      ? s.exact !== null
      : Boolean(s.key.trim());
export const countActiveAdvancedFilters = (s: State): number =>
  [
    s.text_sources.length > 0,
    ...(s.mode === "key"
      ? []
      : [
          scopeSupportsLiveRefs(s.scope) && s.ref_kinds.length > 0,
          (s.first_seen_min ?? s.first_seen_max) !== null,
          scopeSupportsLastSeen(s.scope) && (s.last_seen_min ?? s.last_seen_max) !== null,
          scopeSupportsLiveRefs(s.scope) && (s.speaker_name ?? s.talk_role_id) !== null,
          scopeSupportsLiveRefs(s.scope) &&
            (s.collection_id ?? s.chapter_id ?? s.activity_id) !== null,
          scopeSupportsLiveRefs(s.scope) && s.excel_filename !== null,
        ]),
  ].filter(Boolean).length;

const filterQueryParams = (s: State, effScope: TextScope, trim: boolean) => {
  const str = (v: string | null) => (trim ? u.nonEmpty(v) : v);
  const liveRefs = scopeSupportsLiveRefs(effScope);
  const lastSeen = scopeSupportsLastSeen(effScope);
  return {
    refs: liveRefs && s.ref_kinds.length ? s.ref_kinds.join(",") : undefined,
    fs_kind: s.first_seen_kind !== "value" ? s.first_seen_kind : undefined,
    fs_min: str(s.first_seen_min),
    fs_max: str(s.first_seen_max),
    ls_min: lastSeen ? str(s.last_seen_min) : undefined,
    ls_max: lastSeen ? str(s.last_seen_max) : undefined,
    speaker: liveRefs ? str(s.speaker_name) : undefined,
    role_id: liveRefs ? str(s.talk_role_id) : undefined,
    collection: liveRefs ? str(s.collection_id) : undefined,
    chapter: liveRefs ? s.chapter_id : undefined,
    activity: liveRefs ? s.activity_id : undefined,
    excel: liveRefs ? str(s.excel_filename) : undefined,
  };
};

export function buildTextSearchUrl(
  rawState: State,
  opts: Readonly<{ changelogMode?: boolean; hasChannelDialogue?: boolean }> = {},
): string {
  const changelog = opts.changelogMode ?? false;
  const effScope: TextScope = changelog ? "latest" : rawState.scope;
  const sBase = (opts.hasChannelDialogue ?? true) ? rawState : withClearedDialogueFilters(rawState);
  const s = scopeSupportsLiveRefs(effScope) ? sBase : withClearedLiveRefFilters(sBase);
  const mode: SearchMode = changelog && s.mode === "key" ? "fuzzy" : s.mode;
  const [hasFuzzy, hasExact, notKey] = [
    mode === "fuzzy" && s.q.trim().length > 0,
    mode === "exact" && s.exact !== null,
    mode !== "key",
  ];
  const sort = s.sort && !(s.sort === "relevance" && !hasFuzzy && !hasExact) ? s.sort : undefined;
  const sources = s.text_sources.length
    ? (notKey ? s.text_sources : s.text_sources.slice(0, 1)).join(",")
    : undefined;
  return u.buildQueryUrl(changelog ? "/changelog/text" : "/text", {
    ...u.commonQueryParams({
      channel: s.channel,
      locale: s.locale,
      secondaryLocale: s.secondary_locale,
    }),
    mode: mode !== "fuzzy" ? mode : undefined,
    q: hasFuzzy ? s.q : undefined,
    op: hasFuzzy && s.operator !== "and" ? s.operator : undefined,
    exact: hasExact ? JSON.stringify(s.exact) : undefined,
    cs: mode === "exact" && s.case_sensitive && s.locale === "EN",
    key: mode === "key" ? u.nonEmpty(s.key) : undefined,
    change: changelog && s.changelog && s.changelog !== "all" ? s.changelog : undefined,
    scope: effScope !== "latest" ? effScope : undefined,
    as_of: effScope === "snapshot" ? u.nonEmpty(s.as_of_version) : undefined,
    sources,
    ...(notKey
      ? { ...filterQueryParams(s, effScope, true), sort, ...u.pageParams(s.page, s.limit) }
      : {}),
  });
}

export function buildChannelNavUrl(
  path: string,
  channel: Channel,
  locale?: Locale,
  { allowBetaDialogue = true }: { readonly allowBetaDialogue?: boolean } = {},
): string {
  const [pathname = path] = path.split("?", 2);
  const isDlg = pathname.startsWith("/dialogue") || pathname === "/changelog/dialogue";
  return u.buildQueryUrl(path, {
    channel: !isDlg || allowBetaDialogue ? u.channelQuery(channel) : undefined,
    locale: LOCALE_ROUTE_RE.test(pathname) && locale === "EN" ? "EN" : undefined,
  });
}
export const buildHelperUrl = (
  path: string,
  params: Readonly<Record<string, string | number | undefined | null>>,
  shortSha: string,
) => u.buildQueryUrl(path, { ...params, v: shortSha });

export function buildDocKeysHelperUrl(
  hit: G.SearchHit,
  state: State,
  shortSha: string,
  offset: number,
  limit = 100,
  hasChannelDialogue = true,
): string {
  const effScope: TextScope = state.changelog !== null ? "latest" : state.scope;
  const sBase = hasChannelDialogue ? state : withClearedDialogueFilters(state);
  const s = scopeSupportsLiveRefs(effScope) ? sBase : withClearedLiveRefFilters(sBase);
  const ch = hit.change ?? null;
  const params = {
    doc_id: hit.doc_id,
    channel: u.channelQuery(s.channel),
    locale: hit.locale,
    scope: effScope !== "latest" ? effScope : undefined,
    as_of: effScope === "snapshot" ? u.nonEmpty(s.as_of_version) : undefined,
    change: s.changelog ?? undefined,
    change_kind: ch?.kind,
    old_doc_id: ch?.kind === "modified" ? ch.old_doc_id : undefined,
    sources: s.text_sources.length ? s.text_sources.join(",") : undefined,
    ...filterQueryParams(s, effScope, false),
    limit,
    offset,
  };
  return buildHelperUrl("/_internal/text/doc-keys", params, shortSha);
}
