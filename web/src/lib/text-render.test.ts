import { describe, expect, it } from "vitest";

import type { HydratedKey } from "@/generated/types";
import {
  annotateDiffBlocks,
  buildAnnotatedRuns,
  buildBilingualAlignment,
  buildBilingualDiffAlignment,
  buildExcerptWindow,
  buildMatchedLineExcerpt,
  buildRubyChanges,
  collapseBilingualDiffRows,
  collapseDiffBlocks,
  collectSharedSecondary,
  formatDialogueSpeaker,
  shouldShowKeyVersionSpan,
  type DiffBlock,
} from "@/lib/text-render";

describe("text-render", () => {
  it("positions Genshin CHS and EN point-offset rubies on S single chars and D boundaries", () => {
    const chsSingle = buildAnnotatedRuns(
      "还有鲁科乌暴动的事…",
      [{ offset: 4, text: "地之阴", kind: "S" }],
      [{ start: 2, end: 5 }],
      [{ ruby_index: 0, spans: [{ start: 0, end: 3 }] }],
    );
    const singleRuby = chsSingle.find((run) => run.kind === "ruby");
    expect(singleRuby).toBeDefined();
    expect(singleRuby?.kind === "ruby" && singleRuby.anchorMode).toBe("single");
    expect(singleRuby?.kind === "ruby" && singleRuby.prefixSlices).toEqual([
      { text: "鲁", highlighted: true, clipRight: true },
    ]);
    expect(singleRuby?.kind === "ruby" && singleRuby.baseSlices).toEqual([
      { text: "科", highlighted: true, clipLeft: true, clipRight: true },
    ]);
    expect(singleRuby?.kind === "ruby" && singleRuby.suffixSlices).toEqual([
      { text: "乌", highlighted: true, clipLeft: true },
    ]);
    expect(singleRuby?.kind === "ruby" && singleRuby.rubySlices[0]).toEqual({
      text: "地之阴",
      highlighted: true,
    });

    const chsDouble = buildAnnotatedRuns("果然，圣王陛下说得对", [
      { offset: 4, text: "蒂沙库恩", kind: "D" },
      { offset: 6, text: "卡洛穆特", kind: "D" },
    ]);
    const doubleRubies = chsDouble.filter((run) => run.kind === "ruby");
    expect(doubleRubies).toHaveLength(2);
    expect(
      doubleRubies[0]?.kind === "ruby" && [
        doubleRubies[0].anchorMode,
        doubleRubies[0].prefixSlices.map((s) => s.text).join(""),
        doubleRubies[0].suffixSlices.map((s) => s.text).join(""),
      ],
    ).toEqual(["boundary", "圣", "王"]);
    expect(
      doubleRubies[1]?.kind === "ruby" && [
        doubleRubies[1].anchorMode,
        doubleRubies[1].prefixSlices.map((s) => s.text).join(""),
        doubleRubies[1].suffixSlices.map((s) => s.text).join(""),
      ],
    ).toEqual(["boundary", "陛", "下"]);

    const enSingle = buildAnnotatedRuns("Rukou's gone, and the sky looks so scary...", [
      { offset: 4, text: "The Shadow of the Earth", kind: "S" },
    ]);
    const enSingleRuby = enSingle.find((run) => run.kind === "ruby");
    expect(
      enSingleRuby?.kind === "ruby" && [
        enSingleRuby.anchorMode,
        enSingleRuby.prefixSlices.map((s) => s.text).join(""),
        enSingleRuby.baseSlices.map((s) => s.text).join(""),
        enSingleRuby.suffixSlices.map((s) => s.text).join(""),
      ],
    ).toEqual(["single", "Ruk", "o", "u's"]);

    const enDouble = buildAnnotatedRuns("and Rukou going on a rampage...", [
      { offset: 8, text: "The Shadow of Earth", kind: "D" },
    ]);
    const enDoubleRuby = enDouble.find((run) => run.kind === "ruby");
    expect(
      enDoubleRuby?.kind === "ruby" && [
        enDoubleRuby.anchorMode,
        enDoubleRuby.prefixSlices.map((s) => s.text).join(""),
        enDoubleRuby.suffixSlices.map((s) => s.text).join(""),
      ],
    ).toEqual(["boundary", "Ruko", "u"]);

    const trimmed = buildAnnotatedRuns(
      "花羽会的战士",
      [{ offset: 1, text: "   特拉洛坎", kind: "D" }],
      [],
      [{ ruby_index: 0, spans: [{ start: 3, end: 5 }] }],
    );
    const trimmedRuby = trimmed.find((run) => run.kind === "ruby");
    expect(trimmedRuby?.kind === "ruby" && trimmedRuby.rubyText).toBe("特拉洛坎");
    expect(trimmedRuby?.kind === "ruby" && trimmedRuby.rubySlices).toEqual([
      { text: "特拉", highlighted: true },
      { text: "洛坎", highlighted: false },
    ]);
  });

  it("handles astral Unicode codepoints identically to Python offsets", () => {
    const text = "😀AB";
    const runs = buildAnnotatedRuns(text, [], [{ start: 1, end: 3 }]);
    expect(runs).toEqual([
      {
        kind: "text",
        slices: [
          { text: "😀", highlighted: false },
          { text: "AB", highlighted: true },
        ],
      },
    ]);
  });

  it("builds match-centered excerpts for long multi-line texts", () => {
    const lines = Array.from(
      { length: 20 },
      (_, i) => `Paragraph line ${i + 1} with archival lore content.`,
    );
    const full = lines.join("\n");
    const targetStart = full.indexOf("Paragraph line 14");
    const excerpt = buildExcerptWindow(full, [], [{ start: targetStart, end: targetStart + 17 }]);
    expect(excerpt.mode).toBe("lines");
    expect(excerpt.isCollapsible).toBe(true);
    expect(excerpt.clippedBefore).toBeGreaterThan(0);
    expect(excerpt.clippedAfter).toBeGreaterThan(0);
    expect(excerpt.excerptText).toContain("Paragraph line 14");
    expect(excerpt.excerptHighlights).toHaveLength(1);
    const hl = excerpt.excerptHighlights[0]!;
    expect(Array.from(excerpt.excerptText).slice(hl.start, hl.end).join("")).toBe(
      "Paragraph line 14",
    );

    const matched = buildMatchedLineExcerpt(
      Array.from({ length: 20 }, (_, i) => `中文第 ${i + 1} 行`).join("\n"),
      [],
      excerpt.startLine,
      excerpt.endLine,
    );
    expect(matched.mode).toBe("lines");
    expect(matched.startLine).toBe(excerpt.startLine);
    expect(matched.endLine).toBe(excerpt.endLine);
    expect(matched.excerptText.split("\n")).toHaveLength(excerpt.excerptText.split("\n").length);

    const twoLongLines = `${"A".repeat(400)}\n${"B".repeat(400)}`;
    const clippedTwo = buildExcerptWindow(twoLongLines, [], []);
    expect(clippedTwo.mode).toBe("chars");
    expect(clippedTwo.isCollapsible).toBe(true);
    expect(clippedTwo.excerptText.length).toBeLessThan(twoLongLines.length);
  });

  it("collapses long unchanged diff stretches into expandable chunks", () => {
    const blocks: DiffBlock[] = [
      ...Array.from({ length: 8 }, (_, i) => ({ kind: "equal" as const, text: `line ${i}` })),
      { kind: "insert", text: "new line" },
      ...Array.from({ length: 8 }, (_, i) => ({ kind: "equal" as const, text: `tail ${i}` })),
    ];
    const entries = collapseDiffBlocks(blocks, 2);
    const collapsed = entries.filter((e) => e.kind === "collapsed");
    expect(collapsed).toHaveLength(2);
    expect(collapsed[0]?.kind === "collapsed" && collapsed[0].count).toBe(6);
    expect(collapsed[1]?.kind === "collapsed" && collapsed[1].count).toBe(6);
  });

  it("aligns matching lines or paragraphs and falls back on mismatched counts", () => {
    const aligned = buildBilingualAlignment("第一行\n第二行", [], [], [], "Line one\nLine two", []);
    expect(aligned.aligned).toBe(true);
    expect(aligned.separator).toBe("\n");
    expect(aligned.rows).toHaveLength(2);

    const paraAligned = buildBilingualAlignment(
      "段一\n段一续\n\n段二",
      [],
      [],
      [],
      "Para one\n\nPara two",
      [],
    );
    expect(paraAligned.aligned).toBe(true);
    expect(paraAligned.separator).toBe("\n\n");
    expect(paraAligned.rows).toHaveLength(2);

    const mismatched = buildBilingualAlignment("一\n二\n三", [], [], [], "One", []);
    expect(mismatched.aligned).toBe(false);
  });

  it("aligns bilingual diffs by new-text line index across mixed diff blocks and plain text", () => {
    const primaryBlocks: DiffBlock[] = [
      { kind: "equal", text: "差异记录：" },
      {
        kind: "replace",
        segments: [
          { op: "equal", text: "旧内容" },
          { op: "insert", text: "新增" },
        ],
      },
      { kind: "equal", text: "尾行" },
    ];
    const secondaryBlocks: DiffBlock[] = [
      { kind: "delete", text: "???" },
      { kind: "insert", text: "Divergence Log:" },
      { kind: "insert", text: "Updated line" },
      { kind: "insert", text: "Tail line" },
    ];
    const bothModified = buildBilingualDiffAlignment(
      primaryBlocks,
      "Divergence Log:\nUpdated line\nTail line",
      [],
      secondaryBlocks,
    );
    expect(bothModified.aligned).toBe(true);
    expect(bothModified.rows).toHaveLength(3);
    expect(bothModified.rows[0]?.secondary.kind).toBe("diff");
    expect(
      bothModified.rows[0]?.secondary.kind === "diff" &&
        bothModified.rows[0].secondary.blocks.map((b) => b.kind),
    ).toEqual(["delete", "insert"]);
    expect(bothModified.rows[0]?.changed).toBe(true);
    expect(bothModified.rows[2]?.changed).toBe(true);

    const trailingDeleteBlocks: DiffBlock[] = [
      { kind: "equal", text: "第一行" },
      { kind: "replace", segments: [{ op: "insert", text: "第二行" }] },
      { kind: "delete", text: "被删旧尾行" },
    ];
    const secUnchanged = buildBilingualDiffAlignment(
      trailingDeleteBlocks,
      "First line\nSecond「word」",
      [{ offset: 18, text: "gloss", kind: "S" }],
      [],
    );
    expect(secUnchanged.aligned).toBe(true);
    expect(secUnchanged.rows).toHaveLength(2);
    expect(
      secUnchanged.rows[1]?.primary.kind === "diff" &&
        secUnchanged.rows[1].primary.blocks.map((b) => b.kind),
    ).toEqual(["replace", "delete"]);
    expect(secUnchanged.rows[1]?.secondary.kind).toBe("plain");
    expect(
      secUnchanged.rows[1]?.secondary.kind === "plain" && secUnchanged.rows[1].secondary.rubies,
    ).toEqual([{ offset: 7, text: "gloss", kind: "S" }]);

    const singleLine = buildBilingualDiffAlignment(
      [
        { kind: "delete", text: "old" },
        { kind: "insert", text: "new" },
      ],
      "plain",
      [],
      [],
    );
    expect(singleLine.aligned).toBe(false);

    const allDeletes = buildBilingualDiffAlignment(
      [
        { kind: "delete", text: "a" },
        { kind: "delete", text: "b" },
      ],
      "x\ny",
      [],
      [],
    );
    expect(allDeletes.aligned).toBe(false);

    const mismatched = buildBilingualDiffAlignment(primaryBlocks, "Only one line", [], []);
    expect(mismatched.aligned).toBe(false);
  });

  it("collapses unchanged stretches jointly when either locale has changes", () => {
    const primaryBlocks: DiffBlock[] = Array.from({ length: 20 }, (_, i) =>
      i === 3
        ? {
            kind: "replace" as const,
            segments: [
              { op: "delete" as const, text: "旧" },
              { op: "insert" as const, text: "新" },
            ],
          }
        : { kind: "equal" as const, text: `行 ${i}` },
    );
    const secondaryBlocks: DiffBlock[] = Array.from({ length: 20 }, (_, i) =>
      i === 5
        ? {
            kind: "replace" as const,
            segments: [
              { op: "delete" as const, text: "old" },
              { op: "insert" as const, text: "new" },
            ],
          }
        : { kind: "equal" as const, text: `Line ${i}` },
    );
    const aligned = buildBilingualDiffAlignment(
      primaryBlocks,
      secondaryBlocks.map((_, i) => `Line ${i}`).join("\n"),
      [],
      secondaryBlocks,
    );
    expect(aligned.aligned).toBe(true);
    const entries = collapseBilingualDiffRows(aligned.rows, 2);
    const collapsed = entries.filter((e) => e.kind === "collapsed");
    expect(collapsed).toHaveLength(1);
    expect(collapsed[0]?.kind === "collapsed" && collapsed[0].startIndex).toBe(8);
    expect(collapsed[0]?.kind === "collapsed" && collapsed[0].count).toBe(12);
    const visibleIndexes = entries
      .filter((e) => e.kind === "row")
      .map((e) => (e.kind === "row" ? e.row.index : -1));
    expect(visibleIndexes).toEqual([0, 1, 2, 3, 4, 5, 6, 7]);
  });

  it("deduplicates identical secondary translations and separates differing changelog states", () => {
    const makeKey = (
      text_key: string,
      doc_id: number,
      text: string,
      change?: NonNullable<HydratedKey["secondary"]>["change"],
    ): HydratedKey => ({
      text_key,
      pair_first_seen: "1.0",
      version_spans: "1.0-7.2",
      in_latest_rel: true,
      in_latest_beta: true,
      secondary: {
        doc_id,
        text,
        rubies: [],
        version_spans: "1.0-7.2",
        pair_first_seen: "1.0",
        change,
      },
    });
    const summary = collectSharedSecondary([
      makeKey("k1", 10, "Confirm", { kind: "modified", old_doc_id: 1 }),
      makeKey("k2", 10, "Confirm", { kind: "modified", old_doc_id: 1 }),
      makeKey("k3", 20, "OK"),
      makeKey("k4", 10, "Confirm", { kind: "modified", old_doc_id: 2 }),
      makeKey("k5", 10, "Confirm", null),
    ]);
    expect(summary.shared?.text).toBe("Confirm");
    expect(summary.differingByKey.size).toBe(3);
    expect(summary.differingByKey.get("k3")?.text).toBe("OK");
    expect(summary.differingByKey.get("k4")?.change).toEqual({ kind: "modified", old_doc_id: 2 });
    expect(summary.differingByKey.get("k5")?.change).toBeNull();
  });

  it("formats all 3 speaker signals and deduplicates identical overrides", () => {
    expect(
      formatDialogueSpeaker({
        speaker_name: "克洛琳德",
        override_speaker_name: "主持人",
        title_speaker_name: "克洛琳德饰",
      }),
    ).toEqual({
      rolePrefix: "克洛琳德",
      displayName: "主持人",
      title: "克洛琳德饰",
      primary: "克洛琳德",
      override: "主持人",
    });

    expect(
      formatDialogueSpeaker({
        speaker_name: "雷电将军",
        override_speaker_name: "影",
      }),
    ).toEqual({
      rolePrefix: "雷电将军",
      displayName: "影",
      title: null,
      primary: "雷电将军",
      override: "影",
    });

    expect(
      formatDialogueSpeaker({
        speaker_name: "妮露",
        title_speaker_name: "森林仙子",
      }),
    ).toEqual({
      rolePrefix: null,
      displayName: "妮露",
      title: "森林仙子",
      primary: "妮露",
      override: null,
    });

    expect(
      formatDialogueSpeaker({
        speaker_name: "  Traveler  ",
        override_speaker_name: "Traveler",
        title_speaker_name: "Traveler",
      }),
    ).toEqual({
      rolePrefix: null,
      displayName: "Traveler",
      title: null,
      primary: "Traveler",
      override: null,
    });

    expect(
      formatDialogueSpeaker({
        override_speaker_name: "  主持人  ",
      }),
    ).toEqual({
      rolePrefix: null,
      displayName: "主持人",
      title: null,
      primary: null,
      override: "主持人",
    });

    expect(
      formatDialogueSpeaker({
        title_speaker_name: "  森林仙子  ",
      }),
    ).toEqual({
      rolePrefix: null,
      displayName: "森林仙子",
      title: null,
      primary: null,
      override: null,
    });

    expect(formatDialogueSpeaker({})).toBeNull();
  });

  it("suppresses key version span only when identical single version is active in latest", () => {
    expect(
      shouldShowKeyVersionSpan(
        { version_spans: "7.2", in_latest_rel: true, in_latest_beta: true },
        "7.2",
        "REL",
      ),
    ).toBe(false);
    expect(
      shouldShowKeyVersionSpan(
        { version_spans: "7.2.54", in_latest_rel: false, in_latest_beta: true },
        "7.2.54",
        "BETA",
      ),
    ).toBe(false);
    expect(
      shouldShowKeyVersionSpan(
        { version_spans: "7.2", in_latest_rel: true, in_latest_beta: false },
        "7.2",
        "BETA",
      ),
    ).toBe(true);
    expect(
      shouldShowKeyVersionSpan(
        { version_spans: "6.5-7.2", in_latest_rel: true, in_latest_beta: true },
        "0.9",
        "REL",
      ),
    ).toBe(true);
    expect(
      shouldShowKeyVersionSpan(
        { version_spans: "1.4, 7.2", in_latest_rel: true, in_latest_beta: true },
        "1.4",
        "REL",
      ),
    ).toBe(true);
    expect(
      shouldShowKeyVersionSpan(
        { version_spans: "7.2", in_latest_rel: true, in_latest_beta: true },
        "0.9",
        "REL",
      ),
    ).toBe(true);
    expect(
      shouldShowKeyVersionSpan(
        { version_spans: "1.4", in_latest_rel: false, in_latest_beta: false },
        "1.4",
        "REL",
      ),
    ).toBe(true);
    expect(
      shouldShowKeyVersionSpan(
        { version_spans: "", in_latest_rel: false, in_latest_beta: false },
        "1.4",
        "REL",
      ),
    ).toBe(false);
  });

  it("annotates equal, insert, and replace blocks with rubies and search highlights", () => {
    const newText = "😀开头\n在「梅兹特利」的尼拉\n新增「星光」行";
    const blocks: DiffBlock[] = [
      { kind: "delete", text: "被删除旧行" },
      { kind: "equal", text: "😀开头" },
      {
        kind: "replace",
        segments: [
          { op: "equal", text: "在「梅兹特利」的" },
          { op: "delete", text: "妮" },
          { op: "insert", text: "尼" },
          { op: "equal", text: "拉" },
        ],
      },
      { kind: "insert", text: "新增「星光」行" },
    ];
    const line2Start = Array.from("😀开头\n").length;
    const line3Start = Array.from("😀开头\n在「梅兹特利」的尼拉\n").length;
    const annotated = annotateDiffBlocks(
      blocks,
      newText,
      [
        { offset: line2Start + 3, text: "流泉之众", kind: "D" },
        { offset: line3Start + 3, text: "星辰", kind: "D" },
      ],
      [
        { start: 1, end: 3 },
        { start: line2Start + 2, end: line2Start + 6 },
        { start: line3Start + 3, end: line3Start + 5 },
      ],
      [{ ruby_index: 0, spans: [{ start: 0, end: 2 }] }],
    );

    expect(annotated[0]).toEqual({ kind: "delete", text: "被删除旧行", highlights: [] });
    expect(annotated[1]).toEqual({
      kind: "equal",
      text: "😀开头",
      rubies: [],
      highlights: [{ start: 1, end: 3 }],
      rubyHighlights: [],
    });

    const replaceBlock = annotated[2];
    expect(replaceBlock?.kind).toBe("replace");
    if (replaceBlock?.kind === "replace") {
      expect(replaceBlock.segments[0]).toEqual({
        op: "equal",
        text: "在「梅兹特利」的",
        rubies: [{ offset: 3, text: "流泉之众", kind: "D" }],
        highlights: [{ start: 2, end: 6 }],
        rubyHighlights: [{ ruby_index: 0, spans: [{ start: 0, end: 2 }] }],
      });
      expect(replaceBlock.segments[1]).toEqual({ op: "delete", text: "妮", highlights: [] });
      expect(replaceBlock.segments[2]).toEqual({
        op: "insert",
        text: "尼",
        rubies: [],
        highlights: [],
        rubyHighlights: [],
      });
      expect(replaceBlock.segments[3]).toEqual({
        op: "equal",
        text: "拉",
        rubies: [],
        highlights: [],
        rubyHighlights: [],
      });
    }

    expect(annotated[3]).toEqual({
      kind: "insert",
      text: "新增「星光」行",
      rubies: [{ offset: 3, text: "星辰", kind: "D" }],
      highlights: [{ start: 3, end: 5 }],
      rubyHighlights: [],
    });
  });

  it("preserves point-offset rubies across replace boundaries and falls back cleanly on text mismatch", () => {
    const enText = "The Holy Sovereign Kalomte spoke.";
    const enBlocks: DiffBlock[] = [
      {
        kind: "replace",
        segments: [
          { op: "equal", text: "The Holy Sovereign " },
          { op: "insert", text: "Kalomte " },
          { op: "equal", text: "spoke." },
        ],
      },
    ];
    const enAnnotated = annotateDiffBlocks(enBlocks, enText, [
      { offset: 4, text: "Ti'sakhuun", kind: "S" },
    ]);
    const enReplace = enAnnotated[0];
    expect(enReplace?.kind).toBe("replace");
    if (enReplace?.kind === "replace") {
      const firstSeg = enReplace.segments[0];
      expect(firstSeg?.op).toBe("equal");
      if (firstSeg?.op === "equal") {
        expect(firstSeg.rubies).toEqual([{ offset: 4, text: "Ti'sakhuun", kind: "S" }]);
      }
    }

    const boundaryText = "在「梅兹特利」中";
    const boundaryBlocks: DiffBlock[] = [
      {
        kind: "replace",
        segments: [
          { op: "equal", text: "在「梅兹" },
          { op: "delete", text: "德" },
          { op: "insert", text: "特" },
          { op: "equal", text: "利」中" },
        ],
      },
    ];
    const boundaryAnnotated = annotateDiffBlocks(boundaryBlocks, boundaryText, [
      { offset: 4, text: "流泉之众", kind: "D" },
    ]);
    const boundaryReplace = boundaryAnnotated[0];
    expect(boundaryReplace?.kind).toBe("replace");
    if (boundaryReplace?.kind === "replace") {
      const insSeg = boundaryReplace.segments[2];
      expect(insSeg?.op).toBe("insert");
      if (insSeg?.op === "insert") {
        expect(insSeg.rubies).toEqual([{ offset: 0, text: "流泉之众", kind: "D" }]);
      }
    }

    const mismatched = annotateDiffBlocks(
      [{ kind: "equal", text: "actual" }],
      "different",
      [{ offset: 0, text: "gloss", kind: "S" }],
      [{ start: 0, end: 4 }],
    );
    expect(mismatched).toEqual([
      {
        kind: "equal",
        text: "actual",
        rubies: [],
        highlights: [],
        rubyHighlights: [],
      },
    ]);
  });

  it("computes ruby changes across added, deleted, modified, merged, repositioned, and offset-shift cases", () => {
    expect(buildRubyChanges([], [{ offset: 2, text: "坚强", kind: "D" }])).toEqual([
      { kind: "added", text: "坚强" },
    ]);

    expect(
      buildRubyChanges(
        [
          { offset: 4, text: "Ti'sakhuun", kind: "S" },
          { offset: 19, text: "Kalomte", kind: "S" },
        ],
        [{ offset: 4, text: "Ti'sakhuun", kind: "S" }],
      ),
    ).toEqual([{ kind: "deleted", text: "Kalomte" }]);

    expect(
      buildRubyChanges(
        [
          { offset: 2, text: "Are you stupid", kind: "S" },
          { offset: 20, text: "Well, that make things easier", kind: "S" },
        ],
        [
          { offset: 2, text: "They sound delusional", kind: "S" },
          { offset: 20, text: "But that makes things easier", kind: "S" },
        ],
      ),
    ).toEqual([
      {
        kind: "modified",
        oldTexts: ["Are you stupid"],
        newTexts: ["They sound delusional"],
      },
      {
        kind: "modified",
        oldTexts: ["Well, that make things easier"],
        newTexts: ["But that makes things easier"],
      },
    ]);

    expect(
      buildRubyChanges(
        [
          { offset: 1, text: "蒂沙库恩", kind: "D" },
          { offset: 5, text: "卡洛穆特", kind: "D" },
        ],
        [{ offset: 1, text: "蒂沙库恩·卡洛穆特", kind: "D" }],
      ),
    ).toEqual([
      {
        kind: "modified",
        oldTexts: ["蒂沙库恩", "卡洛穆特"],
        newTexts: ["蒂沙库恩·卡洛穆特"],
      },
    ]);

    const repoText = "Things should become better soon.";
    expect(
      buildRubyChanges(
        [{ offset: 21, text: "Call for backup", kind: "S" }],
        [{ offset: 14, text: "Call for backup", kind: "S" }],
        { oldText: repoText, newText: repoText, baseTextChanged: false },
      ),
    ).toEqual([
      {
        kind: "repositioned",
        text: "Call for backup",
        oldAnchor: "better",
        newAnchor: "become",
        oldOffset: 21,
        newOffset: 14,
      },
    ]);

    expect(
      buildRubyChanges(
        [{ offset: 10, text: "流泉之众", kind: "D" }],
        [{ offset: 12, text: "流泉之众", kind: "D" }],
        {
          oldText: "旧前缀在「梅兹特利」",
          newText: "新增前缀在「梅兹特利」",
          baseTextChanged: true,
        },
      ),
    ).toEqual([]);

    expect(
      buildRubyChanges(
        [{ offset: 4, text: "Byakuya", kind: "S" }],
        [{ offset: 4, text: "Byakuya", kind: "D" }],
        {
          oldText: "The Hyperion shines.",
          newText: "The Hyperion shines.",
          baseTextChanged: false,
        },
      ),
    ).toEqual([]);

    expect(
      buildRubyChanges(
        [{ offset: 5, text: "蒂沙库恩", kind: "S" }],
        [{ offset: 5, text: "蒂沙库恩", kind: "D" }],
        {
          oldText: "果然，圣王陛下说得对",
          newText: "果然，圣王陛下说得对",
          baseTextChanged: false,
        },
      ),
    ).toEqual([]);
  });

  it("projects highlights and rubies onto inline insert segments and old_text_highlights onto deletions", () => {
    const newText = "第一行\n在「新词」的尼拉";
    const blocks: DiffBlock[] = [
      { kind: "delete", text: "旧删除行" },
      { kind: "equal", text: "第一行" },
      {
        kind: "replace",
        segments: [
          { op: "equal", text: "在" },
          { op: "delete", text: "旧词" },
          { op: "insert", text: "「新词」" },
          { op: "equal", text: "的" },
          { op: "delete", text: "妮" },
          { op: "insert", text: "尼" },
          { op: "equal", text: "拉" },
        ],
      },
    ];
    const line2Start = Array.from("第一行\n").length;
    const oldLine2Start = Array.from("旧删除行\n第一行\n").length;
    const annotated = annotateDiffBlocks(
      blocks,
      newText,
      [{ offset: line2Start + 2, text: "新注音", kind: "D" }],
      [
        { start: line2Start + 2, end: line2Start + 4 },
        { start: line2Start + 6, end: line2Start + 8 },
      ],
      [{ ruby_index: 0, spans: [{ start: 0, end: 1 }] }],
      [
        { start: 1, end: 3 },
        { start: oldLine2Start + 1, end: oldLine2Start + 3 },
      ],
    );

    expect(annotated[0]).toEqual({
      kind: "delete",
      text: "旧删除行",
      highlights: [{ start: 1, end: 3 }],
    });
    const rep = annotated[2];
    expect(rep?.kind).toBe("replace");
    if (rep?.kind === "replace") {
      expect(rep.segments[1]).toEqual({
        op: "delete",
        text: "旧词",
        highlights: [{ start: 0, end: 2 }],
      });
      expect(rep.segments[2]).toEqual({
        op: "insert",
        text: "「新词」",
        rubies: [{ offset: 1, text: "新注音", kind: "D" }],
        highlights: [{ start: 1, end: 3 }],
        rubyHighlights: [{ ruby_index: 0, spans: [{ start: 0, end: 1 }] }],
      });
      expect(rep.segments[5]).toEqual({
        op: "insert",
        text: "尼",
        rubies: [],
        highlights: [{ start: 0, end: 1 }],
        rubyHighlights: [],
      });
      expect(rep.segments[6]).toEqual({
        op: "equal",
        text: "拉",
        rubies: [],
        highlights: [{ start: 0, end: 1 }],
        rubyHighlights: [],
      });
    }
  });

  it("never collapses unchanged diff lines or bilingual rows that contain search highlights", () => {
    const lines = Array.from({ length: 16 }, (_, i) => `Line ${i}`);
    const fullText = lines.join("\n");
    const blocks: DiffBlock[] = lines.map((line, i) =>
      i === 14
        ? {
            kind: "replace" as const,
            segments: [
              { op: "delete" as const, text: "Old" },
              { op: "insert" as const, text: line },
            ],
          }
        : { kind: "equal" as const, text: line },
    );
    const line4Start = fullText.indexOf("Line 4");
    const annotated = annotateDiffBlocks(
      blocks,
      fullText,
      [],
      [{ start: line4Start, end: line4Start + 6 }],
    );
    const singleEntries = collapseDiffBlocks(annotated, 2);
    const visibleSingleIndexes = singleEntries
      .filter((e) => e.kind === "block")
      .map((e) => (e.kind === "block" ? e.index : -1));
    expect(visibleSingleIndexes).toContain(4);
    expect(visibleSingleIndexes).toContain(14);

    const aligned = buildBilingualDiffAlignment(
      blocks,
      lines.map((_, i) => `EN ${i}`).join("\n"),
      [],
      [],
      {
        text: fullText,
        highlights: [{ start: line4Start, end: line4Start + 6 }],
      },
    );
    expect(aligned.aligned).toBe(true);
    const bilingualEntries = collapseBilingualDiffRows(aligned.rows, 2);
    const visibleBilingualIndexes = bilingualEntries
      .filter((e) => e.kind === "row")
      .map((e) => (e.kind === "row" ? e.row.index : -1));
    expect(visibleBilingualIndexes).toContain(4);
    expect(visibleBilingualIndexes).toContain(14);
  });

  it("keeps all-equal diff blocks uncollapsed and supports symmetric one-sided bilingual diff alignment", () => {
    const allEqual: DiffBlock[] = Array.from({ length: 10 }, (_, i) => ({
      kind: "equal" as const,
      text: `Line ${i}`,
    }));
    const entries = collapseDiffBlocks(allEqual, 2);
    expect(entries).toHaveLength(10);
    expect(entries.every((e) => e.kind === "block")).toBe(true);

    const symmetric = buildBilingualDiffAlignment(
      [],
      "Line 1\nUpdated line 2",
      [{ offset: 7, text: "gloss", kind: "S" }],
      [
        { kind: "equal", text: "Line 1" },
        {
          kind: "replace",
          segments: [
            { op: "delete", text: "Old" },
            { op: "insert", text: "Updated" },
            { op: "equal", text: " line 2" },
          ],
        },
      ],
      {
        text: "第一行\n第二「词」",
        rubies: [{ offset: 7, text: "注音", kind: "D" }],
        highlights: [{ start: 0, end: 3 }],
      },
    );
    expect(symmetric.aligned).toBe(true);
    expect(symmetric.rows).toHaveLength(2);
    expect(symmetric.rows[0]?.primary).toEqual({
      kind: "plain",
      text: "第一行",
      rubies: [],
      highlights: [{ start: 0, end: 3 }],
      rubyHighlights: [],
      changed: false,
      isBlank: false,
    });
    expect(symmetric.rows[1]?.primary.kind).toBe("plain");
    expect(symmetric.rows[1]?.primary.kind === "plain" && symmetric.rows[1].primary.rubies).toEqual(
      [{ offset: 3, text: "注音", kind: "D" }],
    );
    expect(symmetric.rows[1]?.secondary.kind).toBe("diff");
    expect(symmetric.rows[1]?.changed).toBe(true);
  });
});
