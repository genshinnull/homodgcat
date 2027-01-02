import type { Snippet } from "svelte";
import { render } from "svelte/server";
import { describe, expect, it } from "vitest";

import BilingualText, { makeSecondary } from "@/components/search/BilingualText.svelte";
import { isHistoryRetired } from "@/components/search/KeyHistoryDrawer.svelte";
import TextSearchWorkspace, {
  isItemLiveInChannel,
} from "@/components/search/TextSearchWorkspace.svelte";
import { AppLink, changeBadge, statusBadge } from "@/components/shared";
import type * as T from "@/generated/types";
import enCatalog from "@/i18n/en.json";
import zhHansCatalog from "@/i18n/zh-Hans.json";
import { initI18n } from "@/lib/i18n.svelte.ts";
import { mkHist, mkVersions, rep } from "@/test-helpers.ts";

const BUNDLE: T.BundleInfo = {
  manifest_sha256: "0".repeat(64),
  short_sha: "abc1234",
  built_at_utc: "2026-01-01T00:00:00Z",
  latest_rel: "6.4",
  previous_rel: "6.3",
  latest_beta: "6.5.50",
  previous_beta_base: "6.4",
  effective_latest: {
    rel: { textmap: "6.4", readable: "6.4", subtitle: "6.4", dialogue: "6.4" },
    beta: { textmap: "6.5.50", readable: "6.5.50", subtitle: "6.5.50", dialogue: "6.5.50" },
  },
  has_beta: true,
  has_rel_dialogue: true,
  has_beta_dialogue: true,
  dev_mode: false,
};

const VERSIONS = mkVersions("0.9 4.6 6.4 6.5.50");

const baseState = (ov: Partial<T.TextSearchQueryState> = {}): T.TextSearchQueryState => ({
  channel: "REL",
  locale: "CHS",
  secondary_locale: null,
  mode: "fuzzy",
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
  speaker_name: null,
  talk_role_id: null,
  collection_id: null,
  chapter_id: null,
  activity_id: null,
  excel_filename: null,
  sort: null,
  page: 1,
  limit: 50,
  ...ov,
});

const mkKey = (text_key: string, ov: Partial<T.HydratedKey> = {}): T.HydratedKey => ({
  text_key,
  pair_first_seen: "6.0",
  version_spans: "6.0-6.4",
  span_ranges: [{ start_seq: 1, end_seq: 2 }],
  in_latest_rel: true,
  in_latest_beta: true,
  ...ov,
});

const mkHit = (
  doc_id: number,
  keys: T.HydratedKey[],
  ov: Partial<T.SearchHit> = {},
): T.SearchHit => ({
  doc_id,
  locale: "CHS",
  text_source: "TextMap",
  text: "示例文本",
  rubies: [],
  score: 1,
  value_first_seen: "6.0",
  value_last_seen: "6.4",
  value_span_ranges: [{ start_seq: 1, end_seq: 2 }],
  in_latest_rel: true,
  in_latest_beta: true,
  total_key_count: keys.length,
  keys,
  ...ov,
});

const mkWorkspaceProps = (
  state: T.TextSearchQueryState,
  hits: T.SearchHit[],
  changelogMode = false,
) => ({
  bundle: BUNDLE,
  versions: VERSIONS,
  state,
  response: {
    query: null,
    locale: state.locale,
    secondary_locale: state.secondary_locale,
    channel: state.channel,
    scope: state.scope,
    as_of_version: state.as_of_version,
    changelog: state.changelog,
    sort: state.sort ?? "newest",
    limit: state.limit,
    offset: 0,
    key_limit: 5,
    total: hits.length,
    hits,
  } satisfies T.SearchResponse,
  error: null,
  activeContainerLabel: null,
  maxExactTerms: 16,
  maxQueryChars: 200,
  maxSearchOffset: 2000,
  maxDocKeysOffset: 500,
  changelogMode,
});

const renderSnippetHtml = <Args extends unknown[]>(
  snippet: (...args: Args) => unknown,
  ...args: Args
): string => {
  const children = ((renderer: unknown) => {
    (snippet as unknown as (r: unknown, ...a: Args) => void)(renderer, ...args);
  }) as unknown as Snippet;
  return render(AppLink, { props: { href: "#", children } }).body;
};

describe("uniform change vocabulary", () => {
  it("uses Added/Modified/Removed in EN and 新增/修改/移除 in ZH", () => {
    expect(zhHansCatalog.common.added).toBe("新增");
    expect(zhHansCatalog.common.modified).toBe("修改");
    expect(zhHansCatalog.common.removed).toBe("移除");
    expect(zhHansCatalog.common.filterNew).toBe("{to} 新增");
    expect(zhHansCatalog.common.filterBetaNew).toBe("测试服新增");
    expect(zhHansCatalog.common.badgeAddedIn).toBe("{to} 新增");
    expect(zhHansCatalog.common.badgeModifiedIn).toBe("{to} 修改");
    expect(zhHansCatalog.common.filterChanged).toBe("{to} 改动");
    expect(zhHansCatalog.common.filterBetaChanged).toBe("测试服改动");

    expect(enCatalog.common.added).toBe("Added");
    expect(enCatalog.common.modified).toBe("Modified");
    expect(enCatalog.common.removed).toBe("Removed");
    expect(enCatalog.common.filterNew).toBe("Added in {to}");
    expect(enCatalog.common.filterBetaNew).toBe("BETA Added");
    expect(enCatalog.common.badgeAddedIn).toBe("Added in {to}");
    expect(enCatalog.common.badgeModifiedIn).toBe("Modified in {to}");
    expect(enCatalog.common.filterChanged).toBe("Changed in {to}");
    expect(enCatalog.common.filterBetaChanged).toBe("BETA Changed");
  });
});

describe("shared badge primitives", () => {
  it("renders changeBadge for added, modified, and removed in ZH and EN", async () => {
    await initI18n("zh-Hans");
    expect(renderSnippetHtml(changeBadge, "added")).toContain('data-tone="add"');
    expect(renderSnippetHtml(changeBadge, "added")).toContain("新增");
    expect(renderSnippetHtml(changeBadge, "modified")).toContain('data-tone="mod"');
    expect(renderSnippetHtml(changeBadge, "modified")).toContain("修改");
    expect(renderSnippetHtml(changeBadge, "removed")).toContain('data-tone="del"');
    expect(renderSnippetHtml(changeBadge, "removed")).toContain("移除");
    expect(renderSnippetHtml(changeBadge, "removed")).toContain('data-size="md"');
    expect(renderSnippetHtml(changeBadge, "removed", "px-1.5")).not.toContain('data-size="md"');
    expect(renderSnippetHtml(changeBadge, null)).not.toContain("ui-badge");

    await initI18n("en");
    expect(renderSnippetHtml(changeBadge, "added")).toContain("Added");
    expect(renderSnippetHtml(changeBadge, "modified")).toContain("Modified");
    expect(renderSnippetHtml(changeBadge, "removed")).toContain("Removed");
  });

  it("renders statusBadge with default xs size, optional md size, and version formatting", async () => {
    await initI18n("zh-Hans");
    const newPlain = renderSnippetHtml(statusBadge, "new");
    expect(newPlain).toContain('data-tone="add"');
    expect(newPlain).toContain('data-size="xs"');
    expect(newPlain).toContain("新增");

    const chgPlain = renderSnippetHtml(statusBadge, "changed");
    expect(chgPlain).toContain('data-tone="mod"');
    expect(chgPlain).toContain('data-size="xs"');
    expect(chgPlain).toContain("修改");

    const newVer = renderSnippetHtml(statusBadge, "new", {
      size: "md",
      version: "6.4",
      class: "py-0.5",
    });
    expect(newVer).toContain('data-tone="add"');
    expect(newVer).toContain('data-size="md"');
    expect(newVer).toContain("py-0.5");
    expect(newVer).toContain("6.4 新增");

    const chgVer = renderSnippetHtml(statusBadge, "changed", { version: "6.4" });
    expect(chgVer).toContain('data-tone="mod"');
    expect(chgVer).toContain("6.4 修改");

    expect(renderSnippetHtml(statusBadge, null)).not.toContain("ui-badge");

    await initI18n("en");
    expect(renderSnippetHtml(statusBadge, "new")).toContain("Added");
    expect(renderSnippetHtml(statusBadge, "changed")).toContain("Modified");
    expect(renderSnippetHtml(statusBadge, "new", { version: "6.4" })).toContain("Added in 6.4");
    expect(renderSnippetHtml(statusBadge, "changed", { version: "6.4" })).toContain(
      "Modified in 6.4",
    );
  });
});

describe("BilingualText secondaryChangeKind", () => {
  it("renders added and modified secondary badges in latest and diff modes", async () => {
    await initI18n("zh-Hans");
    const modSec = makeSecondary("New EN", {
      change: {
        kind: "modified",
        old_doc_id: 1,
        diff: [rep(["delete", "Old"], ["insert", "New"])],
      },
    });
    const latestHtml = render(BilingualText, {
      props: {
        primaryLocale: "CHS",
        primaryText: "新文本",
        secondaryLocale: "EN",
        secondary: modSec,
      },
    }).body;
    expect(latestHtml).toContain('data-tone="mod"');
    expect(latestHtml).toContain("修改");

    const diffHtml = render(BilingualText, {
      props: {
        primaryLocale: "CHS",
        primaryText: "新文本",
        secondaryLocale: "EN",
        secondary: modSec,
        primaryDiff: [rep(["delete", "旧文本"], ["insert", "新文本"])],
      },
    }).body;
    expect(diffHtml).toContain('data-tone="mod"');
    expect(diffHtml).toContain("修改");
  });

  it("honors explicit secondaryChangeKind override including removed and null", async () => {
    await initI18n("en");
    const removedHtml = render(BilingualText, {
      props: {
        primaryLocale: "CHS",
        primaryText: "文本",
        secondaryLocale: "EN",
        secondary: null,
        secondaryChangeKind: "removed",
      },
    }).body;
    expect(removedHtml).toContain('data-tone="del"');
    expect(removedHtml).toContain("Removed");

    const suppressedHtml = render(BilingualText, {
      props: {
        primaryLocale: "CHS",
        primaryText: "文本",
        secondaryLocale: "EN",
        secondary: makeSecondary("Text", { change: { kind: "added" } }),
        secondaryChangeKind: null,
      },
    }).body;
    expect(suppressedHtml).not.toContain('data-tone="add"');
  });
});

describe("TextSearchWorkspace retired badges", () => {
  it("evaluates channel liveness per active channel", () => {
    expect(isItemLiveInChannel({ in_latest_rel: true, in_latest_beta: false }, "REL")).toBe(true);
    expect(isItemLiveInChannel({ in_latest_rel: true, in_latest_beta: false }, "BETA")).toBe(false);
    expect(isItemLiveInChannel({ in_latest_rel: false, in_latest_beta: true }, "REL")).toBe(false);
    expect(isItemLiveInChannel({ in_latest_rel: false, in_latest_beta: true }, "BETA")).toBe(true);
  });

  it("stays patch-agnostic on normal /text with scope=latest", async () => {
    await initI18n("zh-Hans");
    const hit = mkHit(1, [mkKey("100", { in_latest_rel: false })], { in_latest_rel: false });
    const html = render(TextSearchWorkspace, {
      props: mkWorkspaceProps(baseState({ scope: "latest" }), [hit], false),
    }).body;
    expect(html).not.toContain('data-tone="del"');
    expect(html).not.toContain('data-tone="add"');
    expect(html).not.toContain('data-tone="mod"');
  });

  it("badges retired hit card once with value_last_seen lifespan without double-badging retired keys", async () => {
    await initI18n("zh-Hans");
    const hit = mkHit(
      1,
      [mkKey("100", { in_latest_rel: false }), mkKey("101", { in_latest_rel: false })],
      { value_first_seen: "0.9", value_last_seen: "4.6", in_latest_rel: false },
    );
    const html = render(TextSearchWorkspace, {
      props: mkWorkspaceProps(baseState({ scope: "all" }), [hit], false),
    }).body;
    expect(html.match(/data-tone="del"/g)).toHaveLength(1);
    expect(html).toContain("0.9–4.6 · 已移除");
  });

  it("badges retired keys individually when the parent hit is still live", async () => {
    await initI18n("zh-Hans");
    const hit = mkHit(
      1,
      [mkKey("100", { in_latest_rel: true }), mkKey("101", { in_latest_rel: false })],
      { in_latest_rel: true },
    );
    const html = render(TextSearchWorkspace, {
      props: mkWorkspaceProps(baseState({ scope: "all" }), [hit], false),
    }).body;
    expect(html.match(/data-tone="del"/g)).toHaveLength(1);
    expect(html).toContain("px-1.5");
  });

  it("uses in_latest_beta when channel is BETA", async () => {
    await initI18n("en");
    const hit = mkHit(1, [mkKey("100", { in_latest_rel: true, in_latest_beta: false })], {
      value_first_seen: "6.0",
      value_last_seen: "6.4",
      in_latest_rel: true,
      in_latest_beta: false,
    });
    const html = render(TextSearchWorkspace, {
      props: mkWorkspaceProps(baseState({ channel: "BETA", scope: "removed" }), [hit], false),
    }).body;
    expect(html.match(/data-tone="del"/g)).toHaveLength(1);
    expect(html).toContain("6.0–6.4 · Removed");
  });

  it("renders 3-parallel-state scope control with versions-only native select when active and sort in results bar", async () => {
    await initI18n("en");
    const sec = makeSecondary("CBT3 English Text", {
      version_spans: "0.9",
      pair_first_seen: "0.9",
    });
    const retiredHit = mkHit(
      10,
      [mkKey("300", { in_latest_rel: false, in_latest_beta: false, secondary: sec })],
      {
        value_first_seen: "0.9",
        value_last_seen: "0.9",
        in_latest_rel: false,
        in_latest_beta: false,
      },
    );
    const persistingHit = mkHit(
      11,
      [
        mkKey("301", {
          in_latest_rel: true,
          excel_refs: [{ filename: "AvatarExcelConfigData", first_line: 12, match_count: 1 }],
        }),
      ],
      { value_first_seen: "0.9", value_last_seen: "6.4", in_latest_rel: true },
    );
    const html = render(TextSearchWorkspace, {
      props: mkWorkspaceProps(
        baseState({ scope: "snapshot", as_of_version: "0.9", secondary_locale: "EN" }),
        [retiredHit, persistingHit],
        false,
      ),
    }).body;
    expect(html).toContain("0.9 · Removed");
    expect(html).toContain("CBT3 English Text");
    expect(html).toContain("AvatarExcelConfigData");
    expect(html).toContain('aria-label="Temporal scope"');
    expect(html).toContain('id="filter-scope"');
    expect(html).toContain('aria-label="Select snapshot version"');
    expect(html).toContain("Patch 0.9");
    expect(html).toContain("Latest (6.4)");
    expect(html).toContain('value="snapshot:0.9"');
    expect(html).not.toContain('value="snapshot:6.4"');
    expect(html).not.toContain("<optgroup");
    expect(html).not.toContain('value="all"');
    expect(html).not.toContain('value="removed"');
    expect(html).toContain("All history");
    expect(html).toContain("Removed");
    expect(html).toContain("order-3 w-full sm:order-none sm:w-auto");
    expect(html).toContain('id="filter-sort"');
    expect(html).not.toContain("Live 6.4 ref");
    expect(html).not.toContain("Links to live");
    expect(html).not.toContain("Search in Changelog");
  });

  it("renders inactive Segment 1 button when scope is all or removed and includes liveVersion on explicit snapshot URL", async () => {
    await initI18n("zh-Hans");
    const allHtml = render(TextSearchWorkspace, {
      props: mkWorkspaceProps(baseState({ scope: "all" }), [mkHit(12, [mkKey("302")])], false),
    }).body;
    expect(allHtml).toContain('aria-label="版本范围"');
    expect(allHtml).not.toContain('id="filter-scope"');
    expect(allHtml).toContain("最新 6.4");
    expect(allHtml).toContain('aria-pressed="true"');

    const remHtml = render(TextSearchWorkspace, {
      props: mkWorkspaceProps(baseState({ scope: "removed" }), [mkHit(12, [mkKey("302")])], false),
    }).body;
    expect(remHtml).not.toContain('id="filter-scope"');
    expect(remHtml).toContain("最新 6.4");

    const snapLiveHtml = render(TextSearchWorkspace, {
      props: mkWorkspaceProps(
        baseState({ scope: "snapshot", as_of_version: "6.4" }),
        [mkHit(12, [mkKey("302")])],
        false,
      ),
    }).body;
    expect(snapLiveHtml).toContain('id="filter-scope"');
    expect(snapLiveHtml).toContain("最新（6.4）");
    expect(snapLiveHtml).toContain('value="snapshot:6.4"');
    expect(snapLiveHtml).toContain("快照 6.4");
  });

  it("keeps changelog badges including secondary modified badge in /changelog/text", async () => {
    await initI18n("zh-Hans");
    const sec = makeSecondary("Updated EN", {
      change: {
        kind: "modified",
        old_doc_id: 9,
        diff: [rep(["delete", "Old"], ["insert", "New"])],
      },
    });
    const hit = mkHit(2, [mkKey("200", { secondary: sec })], {
      change: {
        kind: "modified",
        old_doc_id: 1,
        diff: [rep(["delete", "旧"], ["insert", "新"])],
      },
    });
    const html = render(TextSearchWorkspace, {
      props: mkWorkspaceProps(
        baseState({ secondary_locale: "EN", changelog: "modified" }),
        [hit],
        true,
      ),
    }).body;
    expect(html.match(/data-tone="mod"/g)?.length).toBeGreaterThanOrEqual(2);
    expect(html).not.toContain('id="filter-scope"');
    expect(html).not.toContain('aria-label="版本范围"');
    expect(html).not.toContain("在全量文本中搜索");
  });
});

describe("KeyHistoryDrawer retirement logic", () => {
  it("marks history retired only when non-empty and absent from latest active channel", () => {
    expect(isHistoryRetired([], "REL")).toBe(false);
    expect(isHistoryRetired([], "BETA")).toBe(false);

    const liveRel = [
      mkHist(2, "6.4", "6.4", { in_latest_rel: true, in_latest_beta: false }),
      mkHist(1, "6.0", "6.0-6.3", { in_latest_rel: false, in_latest_beta: false }),
    ];
    expect(isHistoryRetired(liveRel, "REL")).toBe(false);
    expect(isHistoryRetired(liveRel, "BETA")).toBe(true);

    const retiredBoth = [
      mkHist(2, "6.2", "6.2-6.3", { in_latest_rel: false, in_latest_beta: false }),
      mkHist(1, "6.0", "6.0-6.1", { in_latest_rel: false, in_latest_beta: false }),
    ];
    expect(isHistoryRetired(retiredBoth, "REL")).toBe(true);
    expect(isHistoryRetired(retiredBoth, "BETA")).toBe(true);

    const betaOnly = [
      mkHist(3, "6.5.50", "6.5.50", { in_latest_rel: false, in_latest_beta: true }),
    ];
    expect(isHistoryRetired(betaOnly, "REL")).toBe(true);
    expect(isHistoryRetired(betaOnly, "BETA")).toBe(false);
  });
});
