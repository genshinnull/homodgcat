import type * as G from "@/generated/types";
import * as u from "@/lib/url.ts";

type State = G.TextSearchQueryState;
type DlgBundle = Pick<G.BundleInfo, "has_rel_dialogue" | "has_beta_dialogue">;
export type Channel = State["channel"];
export type Locale = State["locale"];
export type SearchMode = State["mode"];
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
  include_history: false,
  changelog: null,
  text_sources: [],
  ref_kinds: [],
  first_seen_kind: "value",
  first_seen_min: null,
  first_seen_max: null,
  ...CLEARED_DIALOGUE,
  excel_filename: null,
  sort: null,
  page: 1,
  limit: 50,
  ...overrides,
});

export const channelHasDialogue = (bundle: DlgBundle, ch: Channel) =>
  ch === "BETA" ? bundle.has_beta_dialogue : bundle.has_rel_dialogue;
export const hasDialogueFilters = (s: State) =>
  (s.speaker_name ?? s.talk_role_id ?? s.collection_id ?? s.chapter_id ?? s.activity_id) !== null;
export const withClearedDialogueFilters = (s: State): State => ({
  ...s,
  ...CLEARED_DIALOGUE,
  ref_kinds: s.ref_kinds.filter((rk) => rk !== "dialogue"),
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
  const nextState: State = {
    ...state,
    channel: next,
    page: 1,
    first_seen_min: drop(state.first_seen_min),
    first_seen_max: drop(state.first_seen_max),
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
          s.ref_kinds.length > 0,
          (s.first_seen_min ?? s.first_seen_max) !== null,
          (s.speaker_name ?? s.talk_role_id) !== null,
          (s.collection_id ?? s.chapter_id ?? s.activity_id) !== null,
          s.excel_filename !== null,
        ]),
  ].filter(Boolean).length;

const filterQueryParams = (s: State, trim: boolean) => {
  const str = (v: string | null) => (trim ? u.nonEmpty(v) : v);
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
  rawState: State,
  opts: Readonly<{ changelogMode?: boolean; hasChannelDialogue?: boolean }> = {},
): string {
  const changelog = opts.changelogMode ?? false;
  const s = (opts.hasChannelDialogue ?? true) ? rawState : withClearedDialogueFilters(rawState);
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
    history: !changelog && s.include_history,
    sources,
    ...(notKey ? { ...filterQueryParams(s, true), sort, ...u.pageParams(s.page, s.limit) } : {}),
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
  const s = hasChannelDialogue ? state : withClearedDialogueFilters(state);
  const ch = hit.change ?? null;
  const params = {
    doc_id: hit.doc_id,
    channel: u.channelQuery(s.channel),
    locale: hit.locale,
    history: s.include_history && s.changelog === null ? "1" : undefined,
    change: s.changelog ?? undefined,
    change_kind: ch?.kind,
    old_doc_id: ch?.kind === "modified" ? ch.old_doc_id : undefined,
    sources: s.text_sources.length ? s.text_sources.join(",") : undefined,
    ...filterQueryParams(s, false),
    limit,
    offset,
  };
  return buildHelperUrl("/_internal/text/doc-keys", params, shortSha);
}
