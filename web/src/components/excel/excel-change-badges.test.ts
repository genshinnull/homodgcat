import type { Snippet } from "svelte";
import { render } from "svelte/server";
import { describe, expect, it } from "vitest";

import ExcelPageLayout from "@/components/excel/ExcelPageLayout.svelte";
import type * as T from "@/generated/types";
import { initI18n } from "@/lib/i18n.svelte.ts";
import ExcelDiff from "@/pages/ExcelDiff.svelte";
import ExcelFile from "@/pages/ExcelFile.svelte";
import ExcelIndex from "@/pages/ExcelIndex.svelte";
import { mkVersions, rep } from "@/test-helpers.ts";

const BUNDLE: T.BundleInfo = {
  manifest_sha256: "0".repeat(64),
  short_sha: "abc1234",
  built_at_utc: "2026-01-01T00:00:00Z",
  latest_rel: "7.3",
  previous_rel: "7.2",
  latest_beta: "7.3.52",
  previous_beta_base: "7.3",
  effective_latest: {
    rel: { textmap: "7.3", readable: "7.3", subtitle: "7.3", dialogue: "7.3" },
    beta: { textmap: "7.3.52", readable: "7.3.52", subtitle: "7.3.52", dialogue: "7.3.52" },
  },
  has_beta: true,
  has_rel_dialogue: true,
  has_beta_dialogue: true,
  dev_mode: false,
};

const VERSIONS = mkVersions("7.2 7.3 7.3.52");
const SUPPORTED_LOCALES: ("CHS" | "EN")[] = ["CHS", "EN"];
const noop = () => {};
const emptyBody = (() => {}) as unknown as Snippet<
  [openHistory: (textKey: string) => void, historyOpen: boolean]
>;

const mkCounts = (
  change_kind: "added" | "modified",
  ov: Partial<T.ExcelDiffCounts> = {},
): T.ExcelDiffCounts => ({
  change_kind,
  added_records: change_kind === "added" ? 5 : 1,
  modified_records: change_kind === "modified" ? 2 : 0,
  removed_records: 0,
  ...ov,
});

const mkFileSummary = (
  filename: string,
  ov: Partial<T.ExcelFileSummary> = {},
): T.ExcelFileSummary => ({
  filename,
  in_rel: true,
  in_beta: true,
  first_seen: "7.0",
  line_count: 100,
  hash_count: 20,
  record_count: 10,
  byte_size: 2048,
  diff: null,
  ...ov,
});

const mkFileMeta = (filename: string, ov: Partial<T.ExcelFileMeta> = {}): T.ExcelFileMeta => ({
  filename,
  channel: "REL",
  locale: "CHS",
  secondary_locale: null,
  first_seen: "7.3",
  total_lines: 120,
  hash_count: 24,
  record_count: 12,
  byte_size: 4096,
  diff: null,
  ...ov,
});

const mkExcelFileProps = (ov: {
  filename?: string;
  state?: Partial<T.ExcelFileQueryState>;
  records_data?: Partial<T.ExcelRecordsResponse> | null;
  file_meta?: Partial<T.ExcelFileMeta> | null;
}): T.ExcelFilePageProps => {
  const filename = ov.filename ?? "AvatarExcelConfigData.json";
  const state: T.ExcelFileQueryState = {
    channel: "REL",
    locale: "CHS",
    secondary_locale: null,
    view: "records",
    q: "",
    cs: false,
    regex: false,
    line: null,
    record: null,
    page: 1,
    limit: 25,
    ...ov.state,
  };
  const records_data: T.ExcelRecordsResponse | null =
    ov.records_data === null
      ? null
      : {
          filename,
          channel: state.channel,
          locale: state.locale,
          secondary_locale: state.secondary_locale,
          first_seen: "7.3",
          total_lines: 120,
          total_records: 2,
          hash_count: 4,
          byte_size: 1024,
          id_field: "id",
          query: null,
          scope: "text",
          matched_total: 2,
          matched_capped: false,
          page: 1,
          limit: 25,
          highlight_record_index: null,
          highlight_line: null,
          diff: null,
          records: [],
          ...ov.records_data,
        };
  const file_meta: T.ExcelFileMeta | null =
    ov.file_meta === null
      ? null
      : mkFileMeta(filename, {
          channel: state.channel,
          locale: state.locale,
          secondary_locale: state.secondary_locale,
          ...ov.file_meta,
        });
  return {
    bundle: BUNDLE,
    supported_locales: SUPPORTED_LOCALES,
    versions: VERSIONS,
    filename,
    state,
    records_data,
    file_meta,
    error: null,
  };
};

const mkExcelDiffProps = (ov: {
  filename?: string;
  state?: Partial<T.ExcelDiffQueryState>;
  diff?: Partial<T.ExcelDiffResponse> | null;
  file_meta?: Partial<T.ExcelFileMeta>;
}): T.ExcelDiffPageProps => {
  const filename = ov.filename ?? "AvatarExcelConfigData.json";
  const state: T.ExcelDiffQueryState = {
    channel: "REL",
    locale: "CHS",
    secondary_locale: null,
    kind: null,
    field: null,
    q: "",
    page: 1,
    limit: 25,
    ...ov.state,
  };
  const diff: T.ExcelDiffResponse | null =
    ov.diff === null
      ? null
      : {
          filename,
          channel: state.channel,
          locale: state.locale,
          secondary_locale: state.secondary_locale,
          from_version: state.channel === "BETA" ? "7.3" : "7.2",
          to_version: state.channel === "BETA" ? "7.3.52" : "7.3",
          first_seen: "7.0",
          counts: mkCounts("modified"),
          id_field: "id",
          total_records: ov.diff?.records?.length ?? 1,
          limit: 25,
          offset: 0,
          field_summaries: [],
          records: [],
          ...ov.diff,
        };
  return {
    bundle: BUNDLE,
    supported_locales: SUPPORTED_LOCALES,
    versions: VERSIONS,
    filename,
    state,
    diff,
    file_meta: mkFileMeta(filename, {
      channel: state.channel,
      locale: state.locale,
      secondary_locale: state.secondary_locale,
      diff: diff?.counts ?? null,
      ...ov.file_meta,
    }),
    counterpart_diff: null,
    error: null,
  };
};

const extractSection = (html: string, tag: string): string => {
  const start = html.indexOf(`<${tag}`);
  const end = html.lastIndexOf(`</${tag}>`);
  return start >= 0 && end >= 0 ? html.slice(start, end + tag.length + 3) : "";
};

describe("ExcelIndex change badges", () => {
  it("shows uniform Added badge for brand-new and BETA-only tables and omits redundant Modified pill", async () => {
    await initI18n("zh-Hans");
    const relHtml = render(ExcelIndex, {
      props: {
        bundle: BUNDLE,
        supported_locales: SUPPORTED_LOCALES,
        versions: VERSIONS,
        state: { channel: "REL", locale: "CHS", q: "" },
        data: {
          channel: "REL",
          locale: "CHS",
          files: [
            mkFileSummary("NewTableExcelConfigData.json", {
              first_seen: "7.3",
              diff: mkCounts("added", { added_records: 8 }),
            }),
            mkFileSummary("ModifiedTableExcelConfigData.json", {
              diff: mkCounts("modified", {
                added_records: 2,
                modified_records: 3,
                removed_records: 1,
              }),
            }),
            mkFileSummary("PlainTableExcelConfigData.json"),
          ],
        },
      },
    }).body;

    const relList = extractSection(relHtml, "ul");
    expect(relList.match(/data-tone="add"/g)).toHaveLength(1);
    expect(relList).toContain('data-size="xs"');
    expect(relList).toContain("新增");
    expect(relList).not.toContain('data-tone="mod"');
    expect(relList).not.toContain("修改");
    expect(relList).toContain("+2");
    expect(relList).toContain("~3");
    expect(relList).toContain("-1");

    await initI18n("en");
    const betaHtml = render(ExcelIndex, {
      props: {
        bundle: BUNDLE,
        supported_locales: SUPPORTED_LOCALES,
        versions: VERSIONS,
        state: { channel: "BETA", locale: "EN", q: "" },
        data: {
          channel: "BETA",
          locale: "EN",
          files: [
            mkFileSummary("BetaOnlyExcelConfigData.json", {
              in_rel: false,
              in_beta: true,
              diff: null,
            }),
            mkFileSummary("BetaModExcelConfigData.json", {
              diff: mkCounts("modified"),
            }),
          ],
        },
      },
    }).body;

    const betaList = extractSection(betaHtml, "ul");
    expect(betaList.match(/data-tone="add"/g)).toHaveLength(1);
    expect(betaList).toContain("Added");
    expect(betaList).not.toContain('data-tone="mod"');
    expect(betaList).not.toContain("Modified");
  });

  it("shows version_spans tooltip only when file spans have gaps or differ from simple debut-to-latest", async () => {
    await initI18n("en");
    const html = render(ExcelIndex, {
      props: {
        bundle: BUNDLE,
        supported_locales: SUPPORTED_LOCALES,
        versions: VERSIONS,
        state: { channel: "REL", locale: "EN", q: "" },
        data: {
          channel: "REL",
          locale: "EN",
          files: [
            mkFileSummary("GappedTableExcelConfigData.json", {
              first_seen: "1.4",
              first_seen_seq: 1,
              version_spans: "1.4-2.8, 4.0-7.3",
              span_ranges: [
                { start_seq: 1, end_seq: 14 },
                { start_seq: 24, end_seq: 53 },
              ],
            }),
            mkFileSummary("ContinuousTableExcelConfigData.json", {
              first_seen: "1.4",
              first_seen_seq: 1,
              version_spans: "1.4-7.3",
              span_ranges: [{ start_seq: 1, end_seq: 53 }],
            }),
          ],
        },
      },
    }).body;

    const list = extractSection(html, "ul");
    expect(list).toContain('title="Archive spans: 1.4-2.8, 4.0-7.3"');
    expect(list).not.toContain('title="Archive spans: 1.4-7.3"');
  });
});

describe("ExcelPageLayout header badge", () => {
  it("renders version-qualified Added badge on brand-new REL and BETA tables and no Modified header badge", async () => {
    const mkLayoutProps = (
      channel: "REL" | "BETA",
      diffCounts: T.ExcelDiffCounts | null,
      diffToVersion?: string | null,
    ) => ({
      page: {
        bundle: BUNDLE,
        versions: VERSIONS,
        supported_locales: SUPPORTED_LOCALES,
        filename: "NewTableExcelConfigData.json",
        state: { channel, locale: "CHS" as const, secondary_locale: null },
      },
      activeTab: "records" as const,
      meta: mkFileMeta("NewTableExcelConfigData.json", { channel, diff: diffCounts }),
      diffCounts,
      diffToVersion,
      onChannelSwitch: noop,
      onLocaleSwitch: noop,
      onSecondaryToggle: noop,
      children: emptyBody,
    });

    await initI18n("zh-Hans");
    const relNew = extractSection(
      render(ExcelPageLayout, { props: mkLayoutProps("REL", mkCounts("added")) }).body,
      "header",
    );
    expect(relNew).toContain('data-tone="add"');
    expect(relNew).toContain('data-size="md"');
    expect(relNew).toContain("7.3 新增");

    const betaNew = extractSection(
      render(ExcelPageLayout, { props: mkLayoutProps("BETA", mkCounts("added"), "7.3.52") }).body,
      "header",
    );
    expect(betaNew).toContain("7.3.52 新增");

    const modHeader = extractSection(
      render(ExcelPageLayout, { props: mkLayoutProps("REL", mkCounts("modified")) }).body,
      "header",
    );
    expect(modHeader).not.toContain('data-tone="add"');
    expect(modHeader).not.toContain('data-tone="mod"');
    expect(modHeader).not.toContain("7.3 修改");
    expect(modHeader).toContain("~2");

    await initI18n("en");
    const enRelNew = extractSection(
      render(ExcelPageLayout, { props: mkLayoutProps("REL", mkCounts("added"), "7.3") }).body,
      "header",
    );
    expect(enRelNew).toContain("Added in 7.3");

    const enBetaNew = extractSection(
      render(ExcelPageLayout, { props: mkLayoutProps("BETA", mkCounts("added"), "7.3.52") }).body,
      "header",
    );
    expect(enBetaNew).toContain("Added in 7.3.52");

    const gappedHeader = extractSection(
      render(ExcelPageLayout, {
        props: {
          ...mkLayoutProps("REL", null, "7.3"),
          meta: mkFileMeta("GappedTableExcelConfigData.json", {
            first_seen: "1.4",
            first_seen_seq: 1,
            version_spans: "1.4-2.8, 4.0-7.3",
            span_ranges: [
              { start_seq: 1, end_seq: 14 },
              { start_seq: 24, end_seq: 53 },
            ],
          }),
        },
      }).body,
      "header",
    );
    expect(gappedHeader).toContain("Archive spans: 1.4-2.8, 4.0-7.3");
    expect(gappedHeader).toContain("border-dashed");
  });
});

describe("ExcelFile change badges", () => {
  it("suppresses per-record Added badges when the entire table is brand-new", async () => {
    await initI18n("zh-Hans");
    const html = render(ExcelFile, {
      props: mkExcelFileProps({
        records_data: {
          diff: mkCounts("added", { added_records: 2 }),
          records: [
            {
              record_index: 0,
              record_id: "1001",
              start_line: 2,
              end_line: 8,
              change_kind: "added",
              text_fields: [{ field: "nameTextMapHash", line: 3, text_key: "11", text: "新条目" }],
              raw_json: "{}",
            },
            {
              record_index: 1,
              record_id: "1002",
              start_line: 9,
              end_line: 15,
              change_kind: "added",
              text_fields: [{ field: "nameTextMapHash", line: 10, text_key: "12", text: "新二" }],
              raw_json: "{}",
            },
          ],
        },
      }),
    }).body;

    expect(extractSection(html, "header")).toContain("7.3 新增");
    const cards = extractSection(html, "article");
    expect(cards).not.toContain('data-tone="add"');
    expect(cards).not.toContain('data-tone="mod"');
  });

  it("keeps record badges on modified tables and renders per-field badges only inside modified records", async () => {
    await initI18n("zh-Hans");
    const html = render(ExcelFile, {
      props: mkExcelFileProps({
        records_data: {
          diff: mkCounts("modified", { added_records: 1, modified_records: 1 }),
          records: [
            {
              record_index: 0,
              record_id: "2001",
              start_line: 2,
              end_line: 10,
              change_kind: "modified",
              text_fields: [
                {
                  field: "titleTextMapHash",
                  line: 3,
                  text_key: "21",
                  text: "改动后的标题",
                  change_kind: "modified",
                },
                {
                  field: "subtitleTextMapHash",
                  line: 4,
                  text_key: "22",
                  text: "新增副标题",
                  change_kind: "added",
                },
                {
                  field: "descTextMapHash",
                  line: 5,
                  text_key: "23",
                  text: "未改动的说明",
                  change_kind: null,
                },
              ],
              raw_json: "{}",
            },
            {
              record_index: 1,
              record_id: "2002",
              start_line: 11,
              end_line: 16,
              change_kind: "added",
              text_fields: [
                {
                  field: "titleTextMapHash",
                  line: 12,
                  text_key: "24",
                  text: "新增整条记录",
                  change_kind: "added",
                },
              ],
              raw_json: "{}",
            },
            {
              record_index: 2,
              record_id: "2003",
              start_line: 17,
              end_line: 22,
              change_kind: null,
              text_fields: [
                { field: "titleTextMapHash", line: 18, text_key: "25", text: "普通记录" },
              ],
              raw_json: "{}",
            },
          ],
        },
      }),
    }).body;

    const header = extractSection(html, "header");
    expect(header).not.toContain('data-tone="mod"');
    expect(header).not.toContain('data-tone="add"');

    const articles = html.match(/<article[\s\S]*?<\/article>/g) ?? [];
    expect(articles).toHaveLength(3);

    const modRec = articles[0]!;
    expect(modRec).toContain('data-tone="mod" data-size="md"');
    expect(modRec).toContain('class="ui-badge px-1.5" data-tone="mod"');
    expect(modRec).toContain('class="ui-badge px-1.5" data-tone="add"');
    expect(modRec.match(/data-tone="mod"/g)).toHaveLength(2);
    expect(modRec.match(/data-tone="add"/g)).toHaveLength(1);

    const addRec = articles[1]!;
    expect(addRec).toContain('data-tone="add" data-size="md"');
    expect(addRec.match(/data-tone="add"/g)).toHaveLength(1);
    expect(addRec).not.toContain("px-1.5");

    const plainRec = articles[2]!;
    expect(plainRec).not.toContain("data-tone=");
  });

  it("shows version-qualified header badge in JSON view for brand-new tables", async () => {
    await initI18n("en");
    const html = render(ExcelFile, {
      props: mkExcelFileProps({
        state: { view: "json" },
        records_data: null,
        file_meta: { diff: mkCounts("added") },
      }),
    }).body;

    expect(extractSection(html, "header")).toContain("Added in 7.3");
    expect(html).not.toContain("era-hist-bars");
    expect(html).not.toContain("era-gutter");
  });
});

describe("ExcelDiff change badges", () => {
  it("suppresses per-record Added badges on brand-new tables while showing header badge", async () => {
    await initI18n("zh-Hans");
    const html = render(ExcelDiff, {
      props: mkExcelDiffProps({
        diff: {
          counts: mkCounts("added", { added_records: 2 }),
          records: [
            {
              change_kind: "added",
              record_id: "3001",
              new_line: 4,
              fields: [{ kind: "added", field: "nameTextMapHash", text_key: "31", text: "新表项" }],
            },
          ],
        },
      }),
    }).body;

    expect(extractSection(html, "header")).toContain("7.3 新增");
    const article = extractSection(html, "article");
    expect(article).not.toContain('data-tone="add"');
  });

  it("keeps per-record badges on modified tables even when filtered by kind", async () => {
    await initI18n("en");
    const html = render(ExcelDiff, {
      props: mkExcelDiffProps({
        state: { kind: "added", locale: "EN" },
        diff: {
          locale: "EN",
          counts: mkCounts("modified", { added_records: 1, modified_records: 2 }),
          records: [
            {
              change_kind: "added",
              record_id: "4001",
              new_line: 10,
              fields: [{ kind: "added", field: "nameTextMapHash", text_key: "41", text: "New EN" }],
            },
          ],
        },
      }),
    }).body;

    expect(extractSection(html, "header")).not.toContain('data-tone="mod"');
    const article = extractSection(html, "article");
    expect(article).toContain('data-tone="add" data-size="md"');
    expect(article).toContain("Added");
  });

  it("renders secondary locale change badges consistently for modified, added, and removed fields", async () => {
    await initI18n("zh-Hans");
    const html = render(ExcelDiff, {
      props: mkExcelDiffProps({
        state: { secondary_locale: "EN" },
        diff: {
          secondary_locale: "EN",
          counts: mkCounts("modified", {
            added_records: 1,
            modified_records: 1,
            removed_records: 1,
          }),
          records: [
            {
              change_kind: "modified",
              record_id: "5001",
              new_line: 20,
              fields: [
                {
                  kind: "modified",
                  field: "modWithSecMod",
                  old_text_key: "51",
                  new_text_key: "51",
                  diff: [rep(["delete", "旧"], ["insert", "新"])],
                  secondary: {
                    kind: "modified",
                    diff: [rep(["delete", "Old"], ["insert", "New"])],
                  },
                },
                {
                  kind: "modified",
                  field: "modWithSecAdd",
                  old_text_key: "52",
                  new_text_key: "52",
                  diff: [rep(["delete", "旧二"], ["insert", "新二"])],
                  secondary: { kind: "added", text: "Added EN" },
                },
                {
                  kind: "modified",
                  field: "modWithSecDel",
                  old_text_key: "53",
                  new_text_key: "53",
                  diff: [rep(["delete", "旧三"], ["insert", "新三"])],
                  secondary: { kind: "removed", text: "Removed EN" },
                },
                {
                  kind: "modified",
                  field: "modWithSecSame",
                  old_text_key: "54",
                  new_text_key: "54",
                  diff: [rep(["delete", "旧四"], ["insert", "新四"])],
                  secondary: { kind: "unchanged", text: "Same EN" },
                },
              ],
            },
            {
              change_kind: "added",
              record_id: "5002",
              new_line: 40,
              fields: [
                {
                  kind: "added",
                  field: "addWithSecAdd",
                  text_key: "61",
                  text: "新增中文",
                  secondary: { kind: "added", text: "Added EN" },
                },
                {
                  kind: "added",
                  field: "addWithSecMod",
                  text_key: "62",
                  text: "新增中文二",
                  secondary: {
                    kind: "modified",
                    diff: [rep(["delete", "Old2"], ["insert", "New2"])],
                  },
                },
                {
                  kind: "added",
                  field: "addWithSecSame",
                  text_key: "63",
                  text: "新增中文三",
                  secondary: { kind: "unchanged", text: "Unchanged EN" },
                },
              ],
            },
            {
              change_kind: "removed",
              record_id: "5003",
              new_line: null,
              fields: [
                {
                  kind: "removed",
                  field: "delWithSecDel",
                  text_key: "71",
                  text: "移除中文",
                  secondary: { kind: "removed", text: "Removed EN" },
                },
                {
                  kind: "removed",
                  field: "delWithSecNull",
                  text_key: "72",
                  text: "移除中文二",
                  secondary: null,
                },
              ],
            },
          ],
        },
      }),
    }).body;

    const articles = html.match(/<article[\s\S]*?<\/article>/g) ?? [];
    expect(articles).toHaveLength(3);

    const modRec = articles[0]!;
    expect(modRec.match(/class="ui-badge px-1\.5" data-tone="mod"/g)).toHaveLength(5);
    expect(modRec.match(/class="ui-badge px-1\.5" data-tone="add"/g)).toHaveLength(1);
    expect(modRec.match(/class="ui-badge px-1\.5" data-tone="del"/g)).toHaveLength(1);

    const addRec = articles[1]!;
    expect(addRec).toContain('data-tone="add" data-size="md"');
    expect(addRec.match(/class="ui-badge px-1\.5" data-tone="add"/g)).toHaveLength(1);
    expect(addRec.match(/class="ui-badge px-1\.5" data-tone="mod"/g)).toHaveLength(1);
    expect(addRec).not.toContain('data-tone="del"');

    const delRec = articles[2]!;
    expect(delRec).toContain('data-tone="del" data-size="md"');
    expect(delRec.match(/class="ui-badge px-1\.5" data-tone="del"/g)).toHaveLength(1);
    expect(delRec).not.toContain('data-tone="add"');
    expect(delRec).not.toContain('data-tone="mod"');
  });
});
