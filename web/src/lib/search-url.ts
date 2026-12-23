import type { BundleInfo, SearchHit, TextSearchQueryState, VersionOption } from "@/generated/types";

export type Channel = TextSearchQueryState["channel"];
export type Locale = TextSearchQueryState["locale"];
export type SearchMode = TextSearchQueryState["mode"];
export type TextSource = TextSearchQueryState["text_sources"][number];
export type RefKind = TextSearchQueryState["ref_kinds"][number];
export type SearchSort = NonNullable<TextSearchQueryState["sort"]>;
export type ChangelogFilter = NonNullable<TextSearchQueryState["changelog"]>;

const DEFAULT_PAGE_SIZE = 50;

export function createDefaultSearchState(
  overrides: Partial<TextSearchQueryState> = {},
): TextSearchQueryState {
  return {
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
    limit: DEFAULT_PAGE_SIZE,
    ...overrides,
  };
}

export function channelHasDialogue(
  bundle: Pick<BundleInfo, "has_rel_dialogue" | "has_beta_dialogue">,
  channel: Channel,
): boolean {
  return channel === "BETA" ? bundle.has_beta_dialogue : bundle.has_rel_dialogue;
}

export function switchTextSearchChannel(
  state: TextSearchQueryState,
  next: Channel,
  context: {
    readonly versions: readonly VersionOption[];
    readonly bundle: Pick<BundleInfo, "has_rel_dialogue" | "has_beta_dialogue">;
  },
): TextSearchQueryState {
  let nextState: TextSearchQueryState = {
    ...state,
    channel: next,
    page: 1,
  };
  if (next === "REL") {
    const betaLabels = new Set(
      context.versions.filter((v) => v.channel === "BETA").map((v) => v.label),
    );
    nextState = {
      ...nextState,
      first_seen_min:
        nextState.first_seen_min !== null && betaLabels.has(nextState.first_seen_min)
          ? null
          : nextState.first_seen_min,
      first_seen_max:
        nextState.first_seen_max !== null && betaLabels.has(nextState.first_seen_max)
          ? null
          : nextState.first_seen_max,
    };
  }
  if (!channelHasDialogue(context.bundle, next)) {
    nextState = withClearedDialogueFilters(nextState);
  }
  return nextState;
}

export function hasDialogueFilters(state: TextSearchQueryState): boolean {
  return (
    state.speaker_name !== null ||
    state.talk_role_id !== null ||
    state.collection_id !== null ||
    state.chapter_id !== null ||
    state.activity_id !== null
  );
}

export function withClearedDialogueFilters(state: TextSearchQueryState): TextSearchQueryState {
  return {
    ...state,
    speaker_name: null,
    talk_role_id: null,
    collection_id: null,
    chapter_id: null,
    activity_id: null,
    ref_kinds: state.ref_kinds.filter((rk) => rk !== "dialogue"),
  };
}

export function hasActiveQuery(state: TextSearchQueryState): boolean {
  if (state.mode === "fuzzy") {
    return state.q.trim().length > 0;
  }
  if (state.mode === "exact") {
    return state.exact !== null;
  }
  return state.key.trim().length > 0;
}

export function countActiveAdvancedFilters(state: TextSearchQueryState): number {
  if (state.mode === "key") {
    return state.text_sources.length > 0 ? 1 : 0;
  }
  let count = 0;
  if (state.text_sources.length > 0) count += 1;
  if (state.ref_kinds.length > 0) count += 1;
  if (state.first_seen_min !== null || state.first_seen_max !== null) count += 1;
  if (state.speaker_name !== null || state.talk_role_id !== null) count += 1;
  if (state.collection_id !== null || state.chapter_id !== null || state.activity_id !== null) {
    count += 1;
  }
  if (state.excel_filename !== null) count += 1;
  return count;
}

function buildTextSearchParams(
  rawState: TextSearchQueryState,
  options: { readonly changelogMode?: boolean; readonly hasChannelDialogue?: boolean } = {},
): URLSearchParams {
  const changelogMode = options.changelogMode ?? false;
  const hasChannelDialogue = options.hasChannelDialogue ?? true;
  const state = hasChannelDialogue ? rawState : withClearedDialogueFilters(rawState);
  const params = new URLSearchParams();

  if (state.channel !== "REL") {
    params.set("channel", state.channel);
  }
  if (state.locale !== "CHS") {
    params.set("locale", state.locale);
  }
  if (state.secondary_locale !== null) {
    params.set("secondary", "1");
  }

  const effectiveMode: SearchMode = changelogMode && state.mode === "key" ? "fuzzy" : state.mode;
  if (effectiveMode !== "fuzzy") {
    params.set("mode", effectiveMode);
  }

  if (effectiveMode === "fuzzy") {
    if (state.q.trim().length > 0) {
      params.set("q", state.q);
      if (state.operator !== "and") {
        params.set("op", state.operator);
      }
    }
  } else if (effectiveMode === "exact") {
    if (state.exact !== null) {
      params.set("exact", JSON.stringify(state.exact));
    }
    if (state.case_sensitive && state.locale === "EN") {
      params.set("cs", "1");
    }
  } else if (state.key.trim().length > 0) {
    params.set("key", state.key.trim());
  }

  if (changelogMode) {
    if (state.changelog !== null && state.changelog !== "all") {
      params.set("change", state.changelog);
    }
  } else if (state.include_history) {
    params.set("history", "1");
  }

  if (state.text_sources.length > 0) {
    const sources = effectiveMode === "key" ? state.text_sources.slice(0, 1) : state.text_sources;
    params.set("sources", sources.join(","));
  }

  if (effectiveMode !== "key") {
    if (state.ref_kinds.length > 0) {
      params.set("refs", state.ref_kinds.join(","));
    }
    if (state.first_seen_kind !== "value") {
      params.set("fs_kind", state.first_seen_kind);
    }
    if (state.first_seen_min !== null && state.first_seen_min.trim().length > 0) {
      params.set("fs_min", state.first_seen_min.trim());
    }
    if (state.first_seen_max !== null && state.first_seen_max.trim().length > 0) {
      params.set("fs_max", state.first_seen_max.trim());
    }
    if (state.speaker_name !== null && state.speaker_name.trim().length > 0) {
      params.set("speaker", state.speaker_name.trim());
    }
    if (state.talk_role_id !== null && state.talk_role_id.trim().length > 0) {
      params.set("role_id", state.talk_role_id.trim());
    }
    if (state.collection_id !== null && state.collection_id.trim().length > 0) {
      params.set("collection", state.collection_id.trim());
    }
    if (state.chapter_id !== null) {
      params.set("chapter", String(state.chapter_id));
    }
    if (state.activity_id !== null) {
      params.set("activity", String(state.activity_id));
    }
    if (state.excel_filename !== null && state.excel_filename.trim().length > 0) {
      params.set("excel", state.excel_filename.trim());
    }
    const queryPresent =
      (effectiveMode === "fuzzy" && state.q.trim().length > 0) ||
      (effectiveMode === "exact" && state.exact !== null);
    if (state.sort !== null && !(state.sort === "relevance" && !queryPresent)) {
      params.set("sort", state.sort);
    }
    if (state.page > 1) {
      params.set("page", String(state.page));
    }
    if (state.limit !== DEFAULT_PAGE_SIZE) {
      params.set("limit", String(state.limit));
    }
  }

  return params;
}

export function buildTextSearchUrl(
  state: TextSearchQueryState,
  options: { readonly changelogMode?: boolean; readonly hasChannelDialogue?: boolean } = {},
): string {
  const basePath = options.changelogMode ? "/changelog/text" : "/text";
  const qs = buildTextSearchParams(state, options).toString();
  return qs ? `${basePath}?${qs}` : basePath;
}

export function buildChannelNavUrl(
  path: string,
  channel: Channel,
  locale?: Locale,
  options: { readonly allowBetaDialogue?: boolean } = {},
): string {
  const [pathname = path, rawQuery = ""] = path.split("?", 2);
  const params = new URLSearchParams(rawQuery);
  const isDialogueRoute = pathname.startsWith("/dialogue") || pathname === "/changelog/dialogue";
  const allowBeta = !isDialogueRoute || (options.allowBetaDialogue ?? true);
  if (allowBeta && channel === "BETA") {
    params.set("channel", "BETA");
  }
  const supportsLocale =
    pathname === "/text" ||
    pathname === "/excel" ||
    pathname.startsWith("/excel/") ||
    pathname === "/changelog" ||
    pathname === "/changelog/text" ||
    pathname === "/changelog/excel" ||
    pathname === "/changelog/dialogue" ||
    pathname.startsWith("/dialogue");
  if (supportsLocale && locale === "EN") {
    params.set("locale", "EN");
  }
  const qs = params.toString();
  return qs ? `${pathname}?${qs}` : pathname;
}

export function buildHelperUrl(
  path: string,
  params: Readonly<Record<string, string | number | undefined | null>>,
  shortSha: string,
): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && String(value).length > 0) {
      search.set(key, String(value));
    }
  }
  search.set("v", shortSha);
  return `${path}?${search.toString()}`;
}

export function buildDocKeysHelperUrl(
  hit: SearchHit,
  state: TextSearchQueryState,
  shortSha: string,
  offset: number,
  limit = 100,
  hasChannelDialogue = true,
): string {
  const effectiveState = hasChannelDialogue ? state : withClearedDialogueFilters(state);
  const change = hit.change ?? null;
  return buildHelperUrl(
    "/_internal/text/doc-keys",
    {
      doc_id: hit.doc_id,
      channel: effectiveState.channel !== "REL" ? effectiveState.channel : undefined,
      locale: hit.locale,
      history:
        effectiveState.include_history && effectiveState.changelog === null ? "1" : undefined,
      change: effectiveState.changelog ?? undefined,
      change_kind: change?.kind,
      old_doc_id: change?.kind === "modified" ? change.old_doc_id : undefined,
      sources:
        effectiveState.text_sources.length > 0 ? effectiveState.text_sources.join(",") : undefined,
      refs: effectiveState.ref_kinds.length > 0 ? effectiveState.ref_kinds.join(",") : undefined,
      fs_kind:
        effectiveState.first_seen_kind !== "value" ? effectiveState.first_seen_kind : undefined,
      fs_min: effectiveState.first_seen_min,
      fs_max: effectiveState.first_seen_max,
      speaker: effectiveState.speaker_name,
      role_id: effectiveState.talk_role_id,
      collection: effectiveState.collection_id,
      chapter: effectiveState.chapter_id,
      activity: effectiveState.activity_id,
      excel: effectiveState.excel_filename,
      limit,
      offset,
    },
    shortSha,
  );
}
