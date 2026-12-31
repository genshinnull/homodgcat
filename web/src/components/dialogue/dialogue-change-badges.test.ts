import type { Snippet } from "svelte";
import { render } from "svelte/server";
import { describe, expect, it } from "vitest";

import BoundedNavPanel from "@/components/dialogue/BoundedNavPanel.svelte";
import {
  breakdownRow,
  type BreakdownRowMeta,
} from "@/components/dialogue/DialogueChangelogView.svelte";
import DialogueQuestList from "@/components/dialogue/DialogueQuestList.svelte";
import PlayscriptConversation from "@/components/dialogue/PlayscriptConversation.svelte";
import { DrawerDialog } from "@/components/shared";
import * as Ic from "@/components/shared/icons.ts";
import type * as T from "@/generated/types";
import * as ds from "@/lib/dialogue-script.ts";
import { initI18n } from "@/lib/i18n.svelte.ts";
import DialogueActivity from "@/pages/DialogueActivity.svelte";
import DialogueChapter from "@/pages/DialogueChapter.svelte";
import DialogueCollection from "@/pages/DialogueCollection.svelte";
import DialogueIndex from "@/pages/DialogueIndex.svelte";
import DialogueSeries from "@/pages/DialogueSeries.svelte";
import DialogueTag from "@/pages/DialogueTag.svelte";
import { mkConv, mkLine, mkQuest, mkSq, mkSub, mkVersions, rep } from "@/test-helpers.ts";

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
const LOCALES: ("CHS" | "EN")[] = ["CHS", "EN"];
const NOOP = () => {};

const renderSnippetHtml = <Args extends unknown[]>(
  snippet: (...args: Args) => unknown,
  ...args: Args
): string => {
  const children = ((renderer: unknown) => {
    (snippet as unknown as (r: unknown, ...a: Args) => void)(renderer, ...args);
  }) as unknown as Snippet;
  return render(DrawerDialog, {
    props: { open: true, onClose: NOOP, ariaLabel: "test", children },
  }).body;
};

describe("DialogueIndex & DialogueQuestList status badges", () => {
  it("renders uniform statusBadge in DialogueIndex across ZH and EN", async () => {
    const props: T.DialogueIndexPageProps = {
      bundle: BUNDLE,
      supported_locales: LOCALES,
      versions: VERSIONS,
      state: {
        channel: "REL",
        tab: "chapters",
        locale: "CHS",
        quest_family: null,
        chapter_style: null,
        arc: null,
        q: "",
        change: "all",
        page: 1,
        limit: 50,
      },
      counts: {
        chapters: 2,
        quests: 2,
        non_empty_quests: 2,
        activities: 0,
        anecdotes: 0,
        pools: 0,
      },
      quest_tags: [],
      chapters: [
        {
          chapter_id: 1001,
          quest_family: "AQ",
          title: "新增章节",
          quest_count: 1,
          line_count: 10,
          changelog_status: "new",
        },
        {
          chapter_id: 1002,
          quest_family: "WQ",
          title: "修改章节",
          quest_count: 1,
          line_count: 20,
          changelog_status: "changed",
        },
      ],
      quests_page: null,
      activities: [],
      anecdotes: [],
      pools: [],
    };
    await initI18n("zh-Hans");
    const zhHtml = render(DialogueIndex, { props }).body;
    expect(zhHtml).toContain('data-tone="add"');
    expect(zhHtml).toContain('data-tone="mod"');
    expect(zhHtml).toContain("新增");
    expect(zhHtml).toContain("修改");

    await initI18n("en");
    const enHtml = render(DialogueIndex, { props }).body;
    expect(enHtml).toContain("Added");
    expect(enHtml).toContain("Modified");
  });

  it("renders changelog_status badges on DialogueQuestList rows", async () => {
    const quests = [
      {
        collection_id: "quest:1",
        quest_family: "AQ" as const,
        title: "新任务",
        changelog_status: "new" as const,
      },
      {
        collection_id: "quest:2",
        quest_family: "WQ" as const,
        title: "改动任务",
        changelog_status: "changed" as const,
      },
      {
        collection_id: "quest:3",
        quest_family: "EQ" as const,
        title: "未改动任务",
        changelog_status: null,
      },
    ];
    await initI18n("zh-Hans");
    const zhHtml = render(DialogueQuestList, {
      props: { quests, channel: "REL", locale: "CHS", showFamily: true },
    }).body;
    expect(zhHtml.match(/data-tone="add"/g)).toHaveLength(1);
    expect(zhHtml.match(/data-tone="mod"/g)).toHaveLength(1);
    expect(zhHtml).toContain("新增");
    expect(zhHtml).toContain("修改");

    await initI18n("en");
    const enHtml = render(DialogueQuestList, {
      props: { quests, channel: "REL", locale: "EN", showFamily: true },
    }).body;
    expect(enHtml).toContain("Added");
    expect(enHtml).toContain("Modified");
  });
});

describe("Intermediate dialogue detail pages", () => {
  it("renders versioned header, sibling, activity, and quest badges on DialogueChapter", async () => {
    const props: T.DialogueChapterPageProps = {
      bundle: BUNDLE,
      supported_locales: LOCALES,
      versions: VERSIONS,
      channel: "REL",
      locale: "CHS",
      chapter: {
        channel: "REL",
        locale: "CHS",
        chapter: {
          chapter_id: 2001,
          quest_family: "AQ",
          num: "第一章",
          title: "测试章节",
          quest_count: 1,
          conversation_count: 2,
          line_count: 30,
          changelog_status: "new",
        },
        quests: [
          {
            quest_id: 101,
            collection_id: "quest:101",
            quest_family: "AQ",
            title: "章节任务",
            line_count: 30,
            changelog_status: "new",
          },
        ],
        activities: [
          {
            activity_id: 5001,
            title: "关联活动",
            changelog_status: "changed",
          },
        ],
        sibling_chapters: [
          {
            chapter_id: 2001,
            quest_family: "AQ",
            title: "测试章节",
            changelog_status: "new",
          },
          {
            chapter_id: 2002,
            quest_family: "AQ",
            title: "相邻章节",
            changelog_status: "changed",
          },
        ],
        sibling_relation: "group",
      },
    };
    await initI18n("zh-Hans");
    const zhHtml = render(DialogueChapter, { props }).body;
    expect(zhHtml).toContain("7.3 新增");
    expect(zhHtml.match(/data-tone="add"/g)).toHaveLength(3);
    expect(zhHtml.match(/data-tone="mod"/g)).toHaveLength(2);

    await initI18n("en");
    const enHtml = render(DialogueChapter, { props: { ...props, locale: "EN" } }).body;
    expect(enHtml).toContain("Added in 7.3");
    expect(enHtml).toContain("Modified");
  });

  it("renders versioned header, activity, and quest badges on DialogueSeries", async () => {
    const props: T.DialogueSeriesPageProps = {
      bundle: BUNDLE,
      supported_locales: LOCALES,
      versions: VERSIONS,
      channel: "REL",
      locale: "CHS",
      series: {
        channel: "REL",
        locale: "CHS",
        series: {
          series_id: 3001,
          title: "测试系列",
          quest_families: ["WQ"],
          quest_count: 2,
          line_count: 40,
          changelog_status: "changed",
        },
        quests: [
          {
            quest_id: 201,
            collection_id: "quest:201",
            quest_family: "WQ",
            title: "系列新任务",
            changelog_status: "new",
          },
          {
            quest_id: 202,
            collection_id: "quest:202",
            quest_family: "WQ",
            title: "系列旧任务",
            changelog_status: "changed",
          },
        ],
        activities: [
          {
            activity_id: 5002,
            title: "系列活动",
            changelog_status: "new",
          },
        ],
      },
    };
    await initI18n("zh-Hans");
    const zhHtml = render(DialogueSeries, { props }).body;
    expect(zhHtml).toContain("7.3 修改");
    expect(zhHtml.match(/data-tone="add"/g)).toHaveLength(2);
    expect(zhHtml.match(/data-tone="mod"/g)).toHaveLength(2);

    await initI18n("en");
    const enHtml = render(DialogueSeries, { props: { ...props, locale: "EN" } }).body;
    expect(enHtml).toContain("Modified in 7.3");
    expect(enHtml).toContain("Added");
  });

  it("renders versioned header, chapter card, quest, and direct talks badges on DialogueActivity", async () => {
    const props: T.DialogueActivityPageProps = {
      bundle: BUNDLE,
      supported_locales: LOCALES,
      versions: VERSIONS,
      channel: "BETA",
      locale: "CHS",
      activity: {
        channel: "BETA",
        activity_id: 5010,
        locale: "CHS",
        title: "测试活动",
        changelog_status: "changed",
        chapters: [
          {
            chapter_id: 6001,
            quest_family: "EQ",
            title: "活动章节",
            quest_count: 1,
            line_count: 15,
            changelog_status: "new",
          },
        ],
        quests: [
          {
            collection_id: "quest:601",
            kind: "quest",
            quest_family: "EQ",
            title: "活动任务",
            line_count: 10,
            changelog_status: "changed",
          },
        ],
        direct_talks: {
          collection_id: "activity_talk:5010",
          kind: "activity_talk",
          title: "活动大世界对话",
          conversation_count: 3,
          line_count: 12,
          changelog_status: "new",
        },
      },
    };
    await initI18n("zh-Hans");
    const zhHtml = render(DialogueActivity, { props }).body;
    expect(zhHtml).toContain("7.3.52 修改");
    expect(zhHtml.match(/data-tone="add"/g)).toHaveLength(2);
    expect(zhHtml.match(/data-tone="mod"/g)).toHaveLength(2);

    await initI18n("en");
    const enHtml = render(DialogueActivity, { props: { ...props, locale: "EN" } }).body;
    expect(enHtml).toContain("Modified in 7.3.52");
    expect(enHtml).toContain("Added");
  });

  it("renders header badge and change filter pills on DialogueTag for REL and BETA", async () => {
    const mkProps = (
      channel: "REL" | "BETA",
      statuses: readonly ("new" | "changed" | null)[],
      tagStatus: "new" | "changed" | null,
    ): T.DialogueTagPageProps => ({
      bundle: BUNDLE,
      supported_locales: LOCALES,
      versions: VERSIONS,
      channel,
      locale: "CHS",
      tag_data: {
        channel,
        tag: "MAINQUEST_TAG_RANK_ZERO_WQ",
        locale: "CHS",
        changelog_status: tagStatus,
        quests: statuses.map((st, idx) => ({
          quest_id: 700 + idx,
          collection_id: `quest:${700 + idx}`,
          quest_family: "WQ",
          title: `标签任务${idx + 1}`,
          line_count: 10,
          changelog_status: st,
        })),
      },
      all_tags: [
        {
          tag: "MAINQUEST_TAG_RANK_ZERO_WQ",
          quest_count: statuses.length,
          changelog_status: tagStatus,
        },
      ],
    });

    await initI18n("zh-Hans");
    const relZh = render(DialogueTag, {
      props: mkProps("REL", ["new", "changed", null], "changed"),
    }).body;
    expect(relZh).toContain("7.3 修改");
    expect(relZh).toContain("7.3 改动");
    expect(relZh).toContain("7.3 新增");

    const betaZh = render(DialogueTag, {
      props: mkProps("BETA", ["new", "changed"], "changed"),
    }).body;
    expect(betaZh).toContain("7.3.52 修改");
    expect(betaZh).toContain("测试服改动");
    expect(betaZh).toContain("测试服新增");

    const cleanZh = render(DialogueTag, {
      props: mkProps("REL", [null, null], null),
    }).body;
    expect(cleanZh).not.toContain("7.3 改动");
    expect(cleanZh).not.toContain("7.3 新增");

    await initI18n("en");
    const relEn = render(DialogueTag, {
      props: mkProps("REL", ["new", "changed"], "changed"),
    }).body;
    expect(relEn).toContain("Modified in 7.3");
    expect(relEn).toContain("Changed in 7.3");
    expect(relEn).toContain("Added in 7.3");

    const betaEn = render(DialogueTag, {
      props: mkProps("BETA", ["new"], "new"),
    }).body;
    expect(betaEn).toContain("Added in 7.3.52");
    expect(betaEn).toContain("BETA Changed");
    expect(betaEn).toContain("BETA Added");
  });
});

describe("DialogueChangelogView breakdown badges", () => {
  it("renders statusBadge on speaker and redacted voice breakdown rows", async () => {
    const spNew: T.ChangelogSpeakerCollection = {
      collection_id: "quest:801",
      kind: "quest",
      is_bounded: true,
      quest_family: "AQ",
      title: "新剧情",
      is_new_collection: true,
      new_line_count: 15,
    };
    const vcMod: T.ChangelogRedactedVoiceCollection = {
      collection_id: "quest:802",
      kind: "quest",
      is_bounded: true,
      quest_family: "WQ",
      title: "隐藏更新",
      is_new_collection: false,
      redacted_line_count: 8,
      voiced_line_count: 4,
    };
    const meta = (title: string): BreakdownRowMeta => ({
      title,
      tLang: "zh-Hans",
      ch: "",
      href: "/dialogue/collections/quest:801",
      voiced: 0,
      counts: [15, 0, 0, 0],
      icon: Ic.BookOpen,
      label: "阅读对话",
    });

    await initI18n("zh-Hans");
    const newZh = renderSnippetHtml(breakdownRow, spNew, meta("新剧情"), "zh-Hans");
    expect(newZh).toContain('data-tone="add"');
    expect(newZh).toContain("新增");

    const modZh = renderSnippetHtml(breakdownRow, vcMod, meta("隐藏更新"), "zh-Hans");
    expect(modZh).toContain('data-tone="mod"');
    expect(modZh).toContain("修改");

    await initI18n("en");
    const newEn = renderSnippetHtml(breakdownRow, spNew, meta("New Quest"), "en");
    expect(newEn).toContain("Added");
    const modEn = renderSnippetHtml(breakdownRow, vcMod, meta("Redacted Update"), "en");
    expect(modEn).toContain("Modified");
  });
});

describe("DialogueCollection header badges & cutscene bilingual badges", () => {
  const mkColProps = (
    ov: Partial<{
      channel: "REL" | "BETA";
      locale: "CHS" | "EN";
      secondary_locale: "CHS" | "EN" | null;
      changes: boolean;
      detail: Partial<T.CollectionDetail>;
      subtitles: T.SubtitleView[];
    }> = {},
  ): T.DialogueCollectionPageProps => {
    const channel = ov.channel ?? "REL";
    const locale = ov.locale ?? "CHS";
    const secondary_locale = ov.secondary_locale ?? null;
    const detail: T.CollectionDetail = {
      channel,
      locale,
      collection: {
        collection_id: "quest:76142",
        kind: "quest",
        quest_family: "WQ",
        title: "测试合集",
        line_count: 1,
        conversation_count: 1,
      },
      is_bounded: true,
      is_new_in_changelog: false,
      changelog_new_line_count: 0,
      changelog_modified_line_count: 0,
      changelog_redacted_line_count: 0,
      ...ov.detail,
    };
    return {
      bundle: BUNDLE,
      supported_locales: LOCALES,
      versions: VERSIONS,
      state: {
        channel,
        locale,
        secondary_locale,
        view: "conversations",
        changes: ov.changes ?? false,
        speaker: null,
        cue: null,
        conv: null,
        node: null,
        radius: 25,
        page: 1,
        limit: 50,
      },
      detail,
      bounded_content: mkQuest(
        76142,
        [mkSq(76142, 7614201, 1, "步骤一", { subtitles: ov.subtitles ?? [] })],
        { channel, locale, secondary_locale },
      ),
      pool_page: null,
      pool_window: null,
      redacted_page: null,
      error: null,
    };
  };

  it("renders new header badge and BETA redacted-only modified header badge", async () => {
    await initI18n("zh-Hans");
    const newHtml = render(DialogueCollection, {
      props: mkColProps({ detail: { is_new_in_changelog: true } }),
    }).body;
    expect(newHtml).toContain("7.3 新增");
    expect(newHtml).toContain('data-size="md"');

    const betaRedactedHtml = render(DialogueCollection, {
      props: mkColProps({
        channel: "BETA",
        detail: {
          is_new_in_changelog: false,
          changelog_new_line_count: 0,
          changelog_modified_line_count: 0,
          changelog_redacted_line_count: 12,
        },
      }),
    }).body;
    expect(betaRedactedHtml).toContain("7.3.52 修改");
    expect(betaRedactedHtml).toContain('data-tone="mod"');

    const normalUpdatedHtml = render(DialogueCollection, {
      props: mkColProps({
        channel: "BETA",
        detail: {
          is_new_in_changelog: false,
          changelog_new_line_count: 5,
          changelog_redacted_line_count: 12,
        },
      }),
    }).body;
    expect(normalUpdatedHtml).not.toContain("7.3.52 修改");

    await initI18n("en");
    const betaRedactedEn = render(DialogueCollection, {
      props: mkColProps({
        channel: "BETA",
        locale: "EN",
        detail: {
          is_new_in_changelog: false,
          changelog_redacted_line_count: 4,
        },
      }),
    }).body;
    expect(betaRedactedEn).toContain("Modified in 7.3.52");
  });

  it("collapses matching and splits divergent bilingual cutscene subtitle badges", async () => {
    const mod = {
      kind: "modified" as const,
      old_doc_id: 1,
      diff: [rep(["delete", "旧"], ["insert", "新"])],
    };
    await initI18n("zh-Hans");

    const sameHtml = render(DialogueCollection, {
      props: mkColProps({
        secondary_locale: "EN",
        changes: true,
        subtitles: [
          mkSub(901, "CS_SAME", {
            text: "字幕",
            change: { kind: "added" },
            secondary: { text: "Subtitle", change: { kind: "added" } },
          }),
        ],
      }),
    }).body;
    expect(sameHtml).toContain("新增");
    expect(sameHtml).not.toContain("CHS 新增");
    expect(sameHtml).not.toContain("EN 新增");

    const divHtml = render(DialogueCollection, {
      props: mkColProps({
        secondary_locale: "EN",
        changes: true,
        subtitles: [
          mkSub(902, "CS_DIV", {
            text: "新字幕",
            change: mod,
            secondary: { text: "Added EN", change: { kind: "added" } },
          }),
        ],
      }),
    }).body;
    expect(divHtml).toContain("CHS 修改");
    expect(divHtml).toContain("EN 新增");
  });
});

describe("PlayscriptConversation inline and bilingual change badges", () => {
  const renderPlayscript = (
    lines: T.DialogueLineView[],
    opts: {
      locale?: "CHS" | "EN";
      secondaryLocale?: "CHS" | "EN" | null;
      changesMode?: boolean;
      diffDisplayMode?: "diff" | "latest";
    } = {},
  ) =>
    render(PlayscriptConversation, {
      props: {
        channel: "REL",
        conversation: mkConv("quest:1", 1, lines),
        locale: opts.locale ?? "CHS",
        secondaryLocale: opts.secondaryLocale ?? null,
        showTechIds: false,
        changesMode: opts.changesMode ?? true,
        diffDisplayMode: opts.diffDisplayMode ?? "diff",
        copiedId: null,
        onOpenHistory: NOOP,
        onJumpToNode: NOOP,
        onCopyPermalink: NOOP,
        onCopyLine: NOOP,
      },
    }).body;

  it("renders inline badges in single-locale mode without a stacked block row and omits them when changesMode is false", async () => {
    const addLine = mkLine({
      dialog_node_id: 1,
      text: "这是新增台词",
      change: { kind: "added" },
    });
    const modLine = mkLine({
      dialog_node_id: 2,
      seq_idx: 1,
      text: "这是修改台词",
      change: {
        kind: "modified",
        old_doc_id: 10,
        diff: [rep(["delete", "旧"], ["insert", "新"])],
      },
    });
    await initI18n("zh-Hans");
    const html = renderPlayscript([addLine, modLine], { changesMode: true });
    expect(html).toContain("mr-1.5 align-middle");
    expect(html).not.toContain('<div class="mb-1"><span');
    expect(html).toContain("新增");
    expect(html).toContain("修改");

    const offHtml = renderPlayscript([addLine, modLine], { changesMode: false });
    expect(offHtml).not.toContain('data-tone="add"');
    expect(offHtml).not.toContain('data-tone="mod"');
  });

  it("collapses matching bilingual badges and splits divergent badges on regular and choice lines", async () => {
    const mod = {
      kind: "modified" as const,
      old_doc_id: 5,
      diff: [rep(["delete", "旧"], ["insert", "新"])],
    };
    const sameRegular = mkLine({
      dialog_node_id: 10,
      seq_idx: 0,
      text: "同为新增",
      change: { kind: "added" },
      secondary: { text: "Both added", change: { kind: "added" } },
    });
    const sameChoice = mkLine({
      dialog_node_id: 11,
      seq_idx: 1,
      is_choice: true,
      text: "同为修改选项",
      change: mod,
      secondary: { text: "Both modified choice", change: mod },
    });
    await initI18n("zh-Hans");
    const sameHtml = renderPlayscript([sameRegular, sameChoice], {
      secondaryLocale: "EN",
      changesMode: true,
      diffDisplayMode: "latest",
    });
    expect(sameHtml.match(/data-tone="add"/g)).toHaveLength(1);
    expect(sameHtml.match(/data-tone="mod"/g)).toHaveLength(1);
    expect(sameHtml).not.toContain("CHS 新增");
    expect(sameHtml).not.toContain("EN 新增");
    expect(sameHtml).not.toContain("CHS 修改");
    expect(sameHtml).not.toContain("EN 修改");

    const divRegular = mkLine({
      dialog_node_id: 20,
      seq_idx: 0,
      text: "中文修改",
      change: mod,
      secondary: { text: "EN added", change: { kind: "added" } },
    });
    const secOnlyChoice = mkLine({
      dialog_node_id: 21,
      seq_idx: 1,
      is_choice: true,
      text: "仅英文新增选项",
      change: null,
      secondary: { text: "EN choice added", change: { kind: "added" } },
    });
    const divHtml = renderPlayscript([divRegular, secOnlyChoice], {
      secondaryLocale: "EN",
      changesMode: true,
      diffDisplayMode: "latest",
    });
    expect(divHtml).toContain("CHS 修改");
    expect(divHtml.match(/EN 新增/g)).toHaveLength(2);

    await initI18n("en");
    const divEnHtml = renderPlayscript([divRegular], {
      locale: "EN",
      secondaryLocale: "CHS",
      changesMode: true,
      diffDisplayMode: "latest",
    });
    expect(divEnHtml).toContain("EN Modified");
    expect(divEnHtml).toContain("CHS Added");
  });
});

describe("BoundedNavPanel outline change indicators", () => {
  it("renders +N and ~M indicators in Steps outline only when changesMode is true", async () => {
    const c1 = mkConv("quest:9", 1, [
      mkLine({
        conversation_key: "quest:9/talk:1:101:0",
        collection_id: "quest:9",
        dialog_node_id: 1,
        change: { kind: "added" },
      }),
      mkLine({
        conversation_key: "quest:9/talk:1:101:0",
        collection_id: "quest:9",
        dialog_node_id: 2,
        seq_idx: 1,
        change: { kind: "modified", old_doc_id: 1, diff: [] },
      }),
    ]);
    const cUn = mkConv("quest:9", 2, [
      mkLine({
        conversation_key: "quest:9/talk:2:201:0",
        collection_id: "quest:9",
        dialog_node_id: 3,
        change: { kind: "added" },
      }),
    ]);
    const flat = ds.flattenBoundedScript(
      mkQuest(
        9,
        [mkSq(9, 901, 1, "步骤一", { conversations: [c1] }), mkSq(9, 902, 2, "无改动步骤")],
        { unattached_conversations: [cUn] },
      ),
    );
    await initI18n("zh-Hans");

    const onHtml = render(BoundedNavPanel, {
      props: {
        locale: "CHS",
        desktopOpen: true,
        mobileOpen: false,
        changesMode: true,
        speakers: [],
        outline: flat.outline,
        unattachedSummary: flat.unattachedSummary,
        onCloseDesktop: NOOP,
        onCloseMobile: NOOP,
        onJumpToSubquest: NOOP,
        onJumpToUnattached: NOOP,
      },
    }).body;
    expect(onHtml).toContain("text-diff-add-foreground");
    expect(onHtml).toContain("text-diff-mod-foreground");
    expect(onHtml).toContain("+1");
    expect(onHtml).toContain("~1");

    const offHtml = render(BoundedNavPanel, {
      props: {
        locale: "CHS",
        desktopOpen: true,
        mobileOpen: false,
        changesMode: false,
        speakers: [],
        outline: flat.outline,
        unattachedSummary: flat.unattachedSummary,
        onCloseDesktop: NOOP,
        onCloseMobile: NOOP,
        onJumpToSubquest: NOOP,
        onJumpToUnattached: NOOP,
      },
    }).body;
    expect(offHtml).not.toContain("text-diff-add-foreground");
    expect(offHtml).not.toContain("text-diff-mod-foreground");
  });
});
