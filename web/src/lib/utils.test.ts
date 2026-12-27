import { it } from "vitest";

import { is, same } from "@/test-helpers.ts";

import {
  formatMessage,
  getMessages,
  i18n,
  initI18n,
  loadMessages,
  toggleUiLang,
} from "./i18n.svelte.ts";
import { PROJECT_LINKS as L } from "./project.ts";
import { ThemeState } from "./theme.svelte.ts";
import { cn } from "./utils.ts";

it("merges Tailwind classes, loads split i18n catalogs, formats attribution, and toggles theme", async () => {
  is(cn("px-2 py-1", "px-4"), "py-1 px-4");
  const [en, zh] = await Promise.all([loadMessages("en"), loadMessages("zh-Hans")]);
  same(Object.keys(en), Object.keys(zh));
  const names = [en.siteName, zh.siteName, en.footer.githubLabel, zh.footer.githubLabel];
  same(names, ["HomoDGCat", "HomoDGCat", "GitHub", "GitHub"]);
  const subs = [en.siteSubtitle, zh.siteSubtitle];
  same(subs, ["Genshin Impact in-game text archive", "原神游戏内文本归档"]);
  const nav = [en.nav.excel, en.nav.text, en.nav.dialogue, en.nav.changelog, zh.nav.changelog];
  same(nav, ["Excel", "Text", "Dialogue", "Changelog", "改动"]);
  await initI18n("en");
  is(i18n.t.portal.searchSubmit, "Search");
  is(getMessages().portal.searchSubmit, "Search");
  await toggleUiLang();
  is(i18n.t.portal.searchSubmit, "搜索");
  is(getMessages().portal.searchSubmit, "搜索");
  await i18n.setLang("en");
  const p = { project: L.leakflowHandle };
  is(formatMessage(en.footer.projectAttribution, p), "A @GenshinLeakflow project");
  is(formatMessage(zh.footer.projectAttribution, p), "@GenshinLeakflow 出品");
  is(L.leakflowUrl, "https://t.me/GenshinLeakflow");
  is(L.telegramUrl, "https://t.me/homodgcat");
  is(L.githubUrl, "https://github.com/genshinnull/homodgcat");
  is(L.bundleDownloadUrl, "https://storage.homodgcat.wiki/bundle.tar.zst");
  const state = new ThemeState();
  same([state.preference, state.resolved], ["system", "light"]);
  state.toggle();
  same([state.preference, state.resolved], ["dark", "dark"]);
  state.toggle();
  same([state.preference, state.resolved], ["system", "light"]);
  state.dispose();
});

it.each([
  ["Showing {start}-{end} of {total}", { start: 1, end: 20, total: 42 }, "Showing 1-20 of 42"],
  ["Keep {missing} intact", { other: 1 }, "Keep {missing} intact"],
  ["Plain text", undefined, "Plain text"],
] as const)("interpolates message %s", (tpl, params, exp) => is(formatMessage(tpl, params), exp));
