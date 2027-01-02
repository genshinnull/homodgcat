import { expect, it } from "vitest";

import type { HydratedKey } from "@/generated/types";
import * as tr from "@/lib/text-render";
import { del, eq, hl, ins, is, ok, rb, rep, rows, same, seq } from "@/test-helpers.ts";

const j = (s: ReadonlyArray<{ readonly text: string }>) => s.map((x) => x.text).join("");
const ann = (text: string, o: Record<string, unknown> = {}) =>
  Object.assign({ text, rubies: [], highlights: [], rubyHighlights: [] }, o);
const runs = tr.buildAnnotatedRuns;
const biDiff = tr.buildBilingualDiffAlignment;
const annDiff = tr.annotateDiffBlocks;
const rhl = (a: number, b: number) => [{ ruby_index: 0, spans: [hl(a, b)] }];
const opOf = (c: string): "insert" | "delete" | "equal" =>
  c === "+" ? "insert" : c === "-" ? "delete" : "equal";
const mkRep = (s: string) => rep(...s.split("|").map((p) => [opOf(p[0]!), p.slice(1)] as const));
const rubies = (...a: Parameters<typeof runs>) => runs(...a).filter((r) => r.kind === "ruby");

it("positions CHS/EN S and D point-offset rubies and handles astral Unicode", () => {
  const r1 = rubies("还有鲁科乌暴动的事…", [rb(4, "地之阴")], [hl(2, 5)], rhl(0, 3))[0]!;
  same([r1.anchorMode, r1.rubySlices[0]], ["single", { text: "地之阴", highlighted: true }]);
  same(r1.prefixSlices, [{ text: "鲁", highlighted: true, clipRight: true }]);
  same(r1.baseSlices, [{ text: "科", highlighted: true, clipLeft: true, clipRight: true }]);
  same(r1.suffixSlices, [{ text: "乌", highlighted: true, clipLeft: true }]);
  const r2 = rubies("果然，圣王陛下说得对", [rb(4, "蒂沙库恩", "D"), rb(6, "卡洛穆特", "D")]);
  const f2 = r2.map((r) => `${r.anchorMode}:${j(r.prefixSlices)}|${j(r.suffixSlices)}`);
  same(f2, ["boundary:圣|王", "boundary:陛|下"]);
  const s3 = "Rukou's gone, and the sky looks so scary...";
  const r3 = rubies(s3, [rb(4, "The Shadow of the Earth")])[0]!;
  const f3 = `${r3.anchorMode}:${j(r3.prefixSlices)}|${j(r3.baseSlices)}|${j(r3.suffixSlices)}`;
  is(f3, "single:Ruk|o|u's");
  const r4 = rubies("and Rukou going on a rampage...", [rb(8, "The Shadow of Earth", "D")])[0]!;
  is(`${r4.anchorMode}:${j(r4.prefixSlices)}|${j(r4.suffixSlices)}`, "boundary:Ruko|u");
  const r5 = rubies("花羽会的战士", [rb(1, "   特拉洛坎", "D")], [], rhl(3, 5))[0]!;
  is(r5.rubyText, "特拉洛坎");
  expect(r5.rubySlices.map((s) => `${s.text}:${+s.highlighted}`)).toEqual(["特拉:1", "洛坎:0"]);
  const ast = runs("😀AB", [], [hl(1, 3)]);
  expect(
    ast[0]?.kind === "text" && ast[0].slices.map((s) => `${s.text}:${+s.highlighted}`),
  ).toEqual(["😀:0", "AB:1"]);
});

it("builds excerpts, collapses diffs, and aligns bilingual plain and diff text", () => {
  const full = seq(20, (i) => `Paragraph line ${i + 1} with archival lore content.`).join("\n");
  const pos = full.indexOf("Paragraph line 14");
  const ex = tr.buildExcerptWindow(full, [], [hl(pos, pos + 17)]);
  same([ex.mode, ex.isCollapsible, ex.clippedBefore > 0], ["lines", true, true]);
  ok(ex.clippedAfter > 0 && ex.excerptText.includes("Paragraph line 14"));
  const h0 = ex.excerptHighlights[0]!;
  is(ex.excerptHighlights.length, 1);
  is(Array.from(ex.excerptText).slice(h0.start, h0.end).join(""), "Paragraph line 14");
  const zh20 = seq(20, (i) => `中文第 ${i + 1} 行`).join("\n");
  const m = tr.buildMatchedLineExcerpt(zh20, [], ex.startLine, ex.endLine);
  same([m.mode, m.startLine, m.endLine], ["lines", ex.startLine, ex.endLine]);
  is(m.excerptText.split("\n").length, ex.excerptText.split("\n").length);
  const two = `${"A".repeat(400)}\n${"B".repeat(400)}`;
  const cl = tr.buildExcerptWindow(two, [], []);
  same([cl.mode, cl.isCollapsible, cl.excerptText.length < two.length], ["chars", true, true]);
  const [ls8, ts8] = [seq(8, (i) => eq(`line ${i}`)), seq(8, (i) => eq(`tail ${i}`))];
  const cc0 = tr.collapseDiffBlocks([...ls8, ins("new line"), ...ts8], 2);
  expect(cc0.filter((e) => e.kind === "collapsed").map((e) => e.count)).toEqual([6, 6]);
  const biRows = [
    ["第一行\n第二行", "Line one\nLine two", true, "\n", 2],
    ["段一\n段一续\n\n段二", "Para one\n\nPara two", true, "\n\n", 2],
    ["一\n二\n三", "One", false, null, 0],
  ] as const;
  for (const [p, s, a, sep, n] of biRows) {
    const res = tr.buildBilingualAlignment(p, [], [], [], s, []);
    is(res.aligned, a);
    if (a) same([res.separator, res.rows.length], [sep, n]);
  }
  const pB = [eq("差异记录："), mkRep("=旧内容|+新增"), eq("尾行")];
  const sB = [del("???"), ins("Divergence Log:"), ins("Updated line"), ins("Tail line")];
  const both = biDiff(pB, "Divergence Log:\nUpdated line\nTail line", [], sB);
  same([both.aligned, both.rows.length, both.rows[0]?.changed], [true, 3, true]);
  ok(both.rows[2]?.changed);
  const r0s = both.rows[0]?.secondary;
  expect(r0s?.kind === "diff" && r0s.blocks.map((b) => b.kind)).toEqual(["delete", "insert"]);
  const p2 = [eq("第一行"), mkRep("+第二行"), del("被删旧尾行")];
  const secU = biDiff(p2, "First line\nSecond「word」", [rb(18, "gloss")], []);
  same([secU.aligned, secU.rows.length], [true, 2]);
  const [r1p, r1s] = [secU.rows[1]?.primary, secU.rows[1]?.secondary];
  expect(r1p?.kind === "diff" && r1p.blocks.map((b) => b.kind)).toEqual(["replace", "delete"]);
  same(r1s?.kind === "plain" && r1s.rubies, [rb(7, "gloss")]);
  const b0 = biDiff([del("old"), ins("new")], "plain", [], []).aligned;
  const b1 = biDiff([del("a"), del("b")], "x\ny", [], []).aligned;
  same([b0, b1, biDiff(pB, "Only one line", [], []).aligned], [false, false, false]);
  const p20 = seq(20, (i) => (i === 3 ? mkRep("-旧|+新") : eq(`行 ${i}`)));
  const s20 = seq(20, (i) => (i === 5 ? mkRep("-old|+new") : eq(`Line ${i}`)));
  const jt = biDiff(p20, seq(20, (i) => `Line ${i}`).join("\n"), [], s20);
  const col = tr.collapseBilingualDiffRows(jt.rows, 2);
  ok(jt.aligned);
  const cc = col.filter((e) => e.kind === "collapsed").map((e) => `${e.startIndex}:${e.count}`);
  const cr = col.filter((e) => e.kind === "row").map((e) => e.row.index);
  same([cc, cr], [["8:12"], [0, 1, 2, 3, 4, 5, 6, 7]]);
});

it("deduplicates secondary translations and separates differing changelog states", () => {
  const b = { pair_first_seen: "1.0", version_spans: "1.0-7.2", span_ranges: [] };
  type Ch = NonNullable<HydratedKey["secondary"]>["change"];
  const mkK = (k: string, doc_id: number, text: string, change?: Ch): HydratedKey =>
    Object.assign(
      { text_key: k, ...b, in_latest_rel: true, in_latest_beta: true },
      { secondary: { doc_id, text, rubies: [], ...b, change } },
    );
  const m1 = { kind: "modified" as const, old_doc_id: 1 };
  const m2 = { kind: "modified" as const, old_doc_id: 2 };
  const ks = [mkK("k1", 10, "Confirm", m1), mkK("k2", 10, "Confirm", m1), mkK("k3", 20, "OK")];
  const ks2 = [...ks, mkK("k4", 10, "Confirm", m2), mkK("k5", 10, "Confirm", null)];
  const sum = tr.collectSharedSecondary(ks2);
  same([sum.shared?.text, sum.differingByKey.size], ["Confirm", 3]);
  same([sum.differingByKey.get("k3")?.text, sum.differingByKey.get("k4")?.change], ["OK", m2]);
  is(sum.differingByKey.get("k5")?.change, null);
});

const SPK_ROWS =
  "克洛琳德|主持人|克洛琳德饰|克洛琳德|主持人|克洛琳德饰|克洛琳德|主持人;雷电将军|影||雷电将军|影|null|雷电将军|影;妮露||森林仙子|null|妮露|森林仙子|妮露|null;  Traveler  |Traveler|Traveler|null|Traveler|null|Traveler|null;|  主持人  ||null|主持人|null|null|主持人;||  森林仙子  |null|森林仙子|null|null|null;|||";
it.each(rows(SPK_ROWS))("formats speaker #%#", (row) => {
  const [s, o, t, ...rest] = row.split("|");
  const u = (v?: string) => v || undefined;
  const g = tr.formatDialogueSpeaker({
    speaker_name: u(s),
    override_speaker_name: u(o),
    title_speaker_name: u(t),
  });
  const got = g
    ? [g.rolePrefix, g.displayName, g.title, g.primary, g.override].map(String).join("|")
    : null;
  is(got, rest.join("|") || null);
});

const VER_ROWS =
  "7.2|1|1|7.2|REL|0;7.2.54|0|1|7.2.54|BETA|0;7.2|1|0|7.2|BETA|1;6.5-7.2|1|1|0.9|REL|1;1.4, 7.2|1|1|1.4|REL|1;7.2|1|1|0.9|REL|1;1.4|0|0|1.4|REL|1;|0|0|1.4|REL|0";
it.each(rows(VER_ROWS))("versionSpan %s", (row) => {
  const [version_spans = "", r, b, f = "", ch, exp] = row.split("|");
  const k = { version_spans, in_latest_rel: r === "1", in_latest_beta: b === "1" };
  is(tr.shouldShowKeyVersionSpan(k, f, ch as "REL" | "BETA"), exp === "1");
});

it("annotates diff blocks with rubies, highlights, replace boundaries, and old highlights", () => {
  const txt1 = "😀开头\n在「梅兹特利」的尼拉\n新增「星光」行";
  const l2 = Array.from("😀开头\n").length;
  const l3 = Array.from("😀开头\n在「梅兹特利」的尼拉\n").length;
  const r1 = mkRep("=在「梅兹特利」的|-妮|+尼|=拉");
  const b1 = [del("被删除旧行"), eq("😀开头"), r1, ins("新增「星光」行")];
  const rb1 = [rb(l2 + 3, "流泉之众", "D"), rb(l3 + 3, "星辰", "D")];
  const hl1 = [hl(1, 3), hl(l2 + 2, l2 + 6), hl(l3 + 3, l3 + 5)];
  const a1 = annDiff(b1, txt1, rb1, hl1, rhl(0, 2));
  same(a1[0], { kind: "delete", text: "被删除旧行", highlights: [] });
  same(a1[1], ann("😀开头", { kind: "equal", highlights: [hl(1, 3)] }));
  const s0a = { op: "equal", rubies: [rb(3, "流泉之众", "D")], highlights: [hl(2, 6)] };
  const s0 = ann("在「梅兹特利」的", { ...s0a, rubyHighlights: rhl(0, 2) });
  const dNi = { op: "delete", text: "妮", highlights: [] };
  const segs = [s0, dNi, ann("尼", { op: "insert" }), ann("拉", { op: "equal" })];
  same(a1[2], { kind: "replace", segments: segs });
  const i3o = { kind: "insert", rubies: [rb(3, "星辰", "D")], highlights: [hl(3, 5)] };
  same(a1[3], ann("新增「星光」行", i3o));
  const enR = [mkRep("=The Holy Sovereign |+Kalomte |=spoke.")];
  const enA = annDiff(enR, "The Holy Sovereign Kalomte spoke.", [rb(4, "Ti'sakhuun")]);
  const enS = enA[0]?.kind === "replace" ? enA[0].segments[0] : null;
  same(enS?.op === "equal" && enS.rubies, [rb(4, "Ti'sakhuun")]);
  const bdR = [mkRep("=在「梅兹|-德|+特|=利」中")];
  const bdA = annDiff(bdR, "在「梅兹特利」中", [rb(4, "流泉之众", "D")]);
  const bdS = bdA[0]?.kind === "replace" ? bdA[0].segments[2] : null;
  same(bdS?.op === "insert" && bdS.rubies, [rb(0, "流泉之众", "D")]);
  const mis = annDiff([eq("actual")], "different", [rb(0, "gloss")], [hl(0, 4)]);
  same(mis, [ann("actual", { kind: "equal" })]);
  const [p2, o2] = [Array.from("第一行\n").length, Array.from("旧删除行\n第一行\n").length];
  const b2 = [del("旧删除行"), eq("第一行"), mkRep("=在|-旧词|+「新词」|=的|-妮|+尼|=拉")];
  const hl2 = [hl(p2 + 2, p2 + 4), hl(p2 + 6, p2 + 8)];
  const oldH = [hl(1, 3), hl(o2 + 1, o2 + 3)];
  const rb2 = [rb(p2 + 2, "新注音", "D")];
  const a2 = annDiff(b2, "第一行\n在「新词」的尼拉", rb2, hl2, rhl(0, 1), oldH);
  same(a2[0], { kind: "delete", text: "旧删除行", highlights: [hl(1, 3)] });
  if (a2[2]?.kind === "replace") {
    same(a2[2].segments[1], { op: "delete", text: "旧词", highlights: [hl(0, 2)] });
    const s2a = { op: "insert", rubies: [rb(1, "新注音", "D")], highlights: [hl(1, 3)] };
    same(a2[2].segments[2], ann("「新词」", { ...s2a, rubyHighlights: rhl(0, 1) }));
    same(a2[2].segments[5], ann("尼", { op: "insert", highlights: [hl(0, 1)] }));
    same(a2[2].segments[6], ann("拉", { op: "equal", highlights: [hl(0, 1)] }));
  }
});

const pRb1 = (x: string) => {
  const [o, t, k] = x.split(":");
  return rb(+o!, t!, (k || "S") as "D" | "S");
};
const pRb = (s: string) => (s ? rows(s).map(pRb1) : []);
const fmtRc = (c: ReturnType<typeof tr.buildRubyChanges>[number]) =>
  c.kind === "modified"
    ? `mod:${c.oldTexts.join(",")}>${c.newTexts.join(",")}`
    : c.kind === "repositioned"
      ? `repo:${c.text}:${c.oldAnchor}:${c.newAnchor}:${c.oldOffset}:${c.newOffset}`
      : `${c.kind}:${c.text}`;
const RC_ROWS = [
  "|2:坚强:D||added:坚强",
  "4:Ti'sakhuun;19:Kalomte|4:Ti'sakhuun||deleted:Kalomte",
  "2:Are you stupid;20:Well, that make things easier|2:They sound delusional;20:But that makes things easier||mod:Are you stupid>They sound delusional;mod:Well, that make things easier>But that makes things easier",
  "1:蒂沙库恩:D;5:卡洛穆特:D|1:蒂沙库恩·卡洛穆特:D||mod:蒂沙库恩,卡洛穆特>蒂沙库恩·卡洛穆特",
  "21:Call for backup|14:Call for backup|Things should become better soon.|repo:Call for backup:better:become:21:14",
  "10:流泉之众:D|12:流泉之众:D|旧前缀在「梅兹特利」~新增前缀在「梅兹特利」~1|",
  "4:Byakuya:S|4:Byakuya:D|The Hyperion shines.|",
  "5:蒂沙库恩:S|5:蒂沙库恩:D|果然，圣王陛下说得对|",
];
it.each(RC_ROWS)("ruby changes #%#", (row) => {
  const [o = "", n = "", opt = "", exp = ""] = row.split("|");
  const [ot, nt, ch] = opt.split("~");
  const opts = opt ? { oldText: ot!, newText: nt ?? ot!, baseTextChanged: ch === "1" } : undefined;
  is(tr.buildRubyChanges(pRb(o), pRb(n), opts).map(fmtRc).join(";"), exp);
});

it("never collapses highlighted rows, keeps all-equal uncollapsed, and supports symmetric diffs", () => {
  const lines = seq(16, (i) => `Line ${i}`);
  const full = lines.join("\n");
  const blocks = lines.map((l, i) => (i === 14 ? mkRep(`-Old|+${l}`) : eq(l)));
  const l4 = full.indexOf("Line 4");
  const sCol = tr.collapseDiffBlocks(annDiff(blocks, full, [], [hl(l4, l4 + 6)]), 2);
  const sVis = sCol.filter((e) => e.kind === "block").map((e) => e.index);
  ok(sVis.includes(4) && sVis.includes(14));
  const en16 = seq(16, (i) => `EN ${i}`).join("\n");
  const al = biDiff(blocks, en16, [], [], { text: full, highlights: [hl(l4, l4 + 6)] });
  const bCol = tr.collapseBilingualDiffRows(al.rows, 2).filter((e) => e.kind === "row");
  const bVis = bCol.map((e) => e.row.index);
  ok(al.aligned && bVis.includes(4) && bVis.includes(14));
  const eq10 = seq(10, (i) => eq(`Line ${i}`));
  const eqE = tr.collapseDiffBlocks(eq10, 2);
  is(eqE.length, 10);
  ok(eqE.every((e) => e.kind === "block"));
  const pCtx = { text: "第一行\n第二「词」", rubies: [rb(7, "注音", "D")], highlights: [hl(0, 3)] };
  const sBlks = [eq("Line 1"), mkRep("-Old|+Updated|= line 2")];
  const sym = biDiff([], "Line 1\nUpdated line 2", [rb(7, "gloss")], sBlks, pCtx);
  same([sym.aligned, sym.rows.length], [true, 2]);
  const p0o = { kind: "plain", highlights: [hl(0, 3)], changed: false, isBlank: false };
  same(sym.rows[0]?.primary, ann("第一行", p0o));
  same(sym.rows[1]?.primary.kind === "plain" && sym.rows[1].primary.rubies, [rb(3, "注音", "D")]);
  same([sym.rows[1]?.secondary.kind, sym.rows[1]?.changed], ["diff", true]);
});
