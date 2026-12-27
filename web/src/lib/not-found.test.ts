import { it } from "vitest";

import { is, no, ok, rows, same } from "@/test-helpers.ts";

import * as nf from "./not-found.ts";

const B = (b: number, rd: number, bd: number) =>
  Object.assign({ has_beta: !!b, has_rel_dialogue: !!rd, has_beta_dialogue: !!bd });
const BS = { F: B(1, 1, 1), D: B(1, 1, 0), B: B(1, 0, 1), N: B(1, 0, 0), R: B(0, 1, 0) } as const;
type BK = keyof typeof BS;
type Ch = "REL" | "BETA";

const DLG_P =
  "/dialogue /dialogue/?channel=bogus /dialogue#section /dialogue/chapters/10?channel=bogus#top /changelog/dialogue?channel=bogus /changelog/dialogue/?channel=bogus#top";
const NON_P = "/changelog/text /excel/AvatarExcelConfigData /dialogue-extra";
it.each(DLG_P.split(" "))("dialogue path %s", (p) => ok(nf.isDialogueNotFoundPath(p)));
it.each(NON_P.split(" "))("non-dialogue path %s", (p) => no(nf.isDialogueNotFoundPath(p)));

const RETRY =
  "/text?channel=bogus&q=paimon&locale=EN|REL|/text?q=paimon&locale=EN;/text?channel=bogus&q=paimon|BETA|/text?channel=BETA&q=paimon;/text?channel=bogus&q=paimon#s1|REL|/text?q=paimon#s1;/text?channel=bogus&q=paimon#s1|BETA|/text?channel=BETA&q=paimon#s1;/text?channel=a&channel=b&q=1|REL|/text?q=1;/text?channel=a&channel=b&q=1|BETA|/text?channel=BETA&q=1;/?channel=bogus|REL|/;/?channel=bogus|BETA|/?channel=BETA;//evil.com/foo?channel=bogus|REL|/;https://evil.com/foo?channel=bogus|BETA|/?channel=BETA;/\\evil.com?channel=bogus|REL|/; |REL|/";
it.each(rows(RETRY))("retry URL %s", (r) => {
  const [u = "", ch, exp] = r.split("|");
  is(nf.buildChannelRetryUrl(u.trim(), ch as Ch), exp);
});
const CAN =
  "/text?channel=bogus|BETA|F|1;/text?channel=bogus|BETA|R|0;/dialogue/chapters/10?channel=bogus|BETA|F|1;/dialogue/chapters/10?channel=bogus|BETA|D|0;/changelog/dialogue/?channel=bogus#top|BETA|D|0;/changelog/dialogue?channel=bogus|REL|D|1;/dialogue?channel=bogus|REL|B|0;/dialogue?channel=bogus|BETA|B|1;/dialogue?channel=bogus|REL|N|0;/dialogue?channel=bogus|BETA|N|0";
it.each(rows(CAN))("canRetry %s", (r) => {
  const [p = "", ch, bk, f] = r.split("|");
  is(nf.canRetryChannelOnPath(p, ch as Ch, BS[bk as BK]), f === "1");
});

const relUrl = "/excel/RelOnly?locale=EN";
const relM = { channel: "REL" as const, version: "7.3", url: relUrl, is_diff: false };
const nav = (url: string) => ({ kind: "navigate" as const, url });
const loc = (channel: Ch) => ({ kind: "local" as const, channel });
it.each([
  ["excel_file", relM, "/excel/RelOnly?channel=BETA&locale=EN", BS.F, "REL", nav(relUrl)],
  ["excel_file", null, "/excel/NoSuchTable", BS.F, "BETA", loc("BETA")],
  ["channel", null, "/text?channel=bogus&q=star", BS.F, "BETA", nav("/text?channel=BETA&q=star")],
  ["channel", null, "/dialogue?channel=bogus", BS.D, "BETA", loc("BETA")],
] as const)("switch #%#", (reason, otherChannelMatch, currentUrl, bundle, target, exp) => {
  const ctx = { reason, otherChannelMatch, currentUrl, bundle };
  same(nf.resolveNotFoundChannelSwitch(ctx, target), exp);
});

type Sec = Parameters<typeof nf.buildNotFoundSectionLink>[0];
const SEC =
  "|REL|CHS|F|;excel|BETA|EN|F|/excel?channel=BETA&locale=EN;changelog|REL|CHS|F|/changelog;dialogue|BETA|EN|D|/dialogue?locale=EN;dialogue|REL|EN|B|/dialogue?channel=BETA&locale=EN";
it.each(rows(SEC))("section link %s", (r) => {
  const [s, ch, l, bk, href] = r.split("|");
  const sec = (s || null) as Sec;
  const got = nf.buildNotFoundSectionLink(sec, ch as Ch, l as "CHS" | "EN", BS[bk as BK]);
  same(got, href ? { section: sec, href } : null);
});

const ZH_XL = "在{channel} 中未找到 Excel 数据表“{id}”。";
const ZH_V = "可在{channel} 中查看";
const EN_CH = "Chapter #{id} was not found in {channel} dialogue data.";
const MSGS = `${ZH_XL}|zh-Hans|正式服|7.3|Foo|在正式服 7.3 中未找到 Excel 数据表“Foo”。;${ZH_XL}|zh-Hans|正式服||Foo|在正式服中未找到 Excel 数据表“Foo”。;${ZH_V}|zh-Hans|测试服|7.3.50||可在测试服 7.3.50 中查看;${ZH_V}|zh-Hans|测试服|||可在测试服中查看;${EN_CH}|en|REL|7.3|10|Chapter #10 was not found in REL 7.3 dialogue data.;${EN_CH}|en|REL||10|Chapter #10 was not found in REL dialogue data.`;
it.each(rows(MSGS))("format msg #%#", (r) => {
  const [tpl = "", lang, lbl = "", ver, id, exp] = r.split("|");
  const p = id ? { id } : undefined;
  is(nf.formatNotFoundChannelMessage(tpl, lang as "en" | "zh-Hans", lbl, ver || null, p), exp);
});

it("safely decodes valid percent-encoded paths and preserves malformed ones", () => {
  is(nf.safeDecodePath("/CHS/%E6%97%85%E8%A1%8C%E8%80%85"), "/CHS/旅行者");
  is(nf.safeDecodePath("/excel/Avatar%20Skill"), "/excel/Avatar Skill");
  is(nf.safeDecodePath("/bad/%E0%A4%A"), "/bad/%E0%A4%A");
});
