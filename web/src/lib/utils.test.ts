import { describe, expect, it } from "vitest";

import { formatMessage, getMessages, i18n, messages, toggleUiLang } from "./i18n.svelte.ts";
import { PROJECT_LINKS } from "./project.ts";
import { ThemeState } from "./theme.svelte.ts";
import { cn } from "./utils.ts";

describe("cn", () => {
  it("merges Tailwind classes with last-wins semantics", () => {
    expect(cn("px-2 py-1", "px-4")).toBe("py-1 px-4");
  });
});

describe("i18n", () => {
  it("projects English and Simplified Chinese catalogs from messages.json", () => {
    expect(Object.keys(messages.en)).toEqual(Object.keys(messages["zh-Hans"]));
    expect(messages.en.siteName).toBe("HomoDGCat");
    expect(messages["zh-Hans"].siteName).toBe("HomoDGCat");
    expect(messages.en.siteSubtitle).toBe("Genshin Impact in-game text archive");
    expect(messages["zh-Hans"].siteSubtitle).toBe("原神游戏内文本归档");
    expect(messages.en.nav.excel).toBe("Excel");
    expect(messages.en.nav.text).toBe("Text");
    expect(messages.en.nav.dialogue).toBe("Dialogue");
    expect(messages.en.nav.changelog).toBe("Changelog");
    expect(messages["zh-Hans"].nav.changelog).toBe("改动");
    i18n.setLang("en");
    expect(getMessages().portal.searchSubmit).toBe("Search");
    toggleUiLang();
    expect(getMessages().portal.searchSubmit).toBe("搜索");
    i18n.setLang("en");
  });

  it("formats footer attribution and exposes official project links", () => {
    expect(
      formatMessage(messages.en.footer.projectAttribution, {
        project: PROJECT_LINKS.leakflowHandle,
      }),
    ).toBe("A @GenshinLeakflow project");
    expect(
      formatMessage(messages["zh-Hans"].footer.projectAttribution, {
        project: PROJECT_LINKS.leakflowHandle,
      }),
    ).toBe("@GenshinLeakflow 出品");
    expect(messages.en.footer.githubLabel).toBe("GitHub");
    expect(messages["zh-Hans"].footer.githubLabel).toBe("GitHub");
    expect(PROJECT_LINKS.leakflowUrl).toBe("https://t.me/GenshinLeakflow");
    expect(PROJECT_LINKS.telegramUrl).toBe("https://t.me/homodgcat");
    expect(PROJECT_LINKS.githubUrl).toBe("https://github.com/genshinnull/homodgcat");
    expect(PROJECT_LINKS.bundleDownloadUrl).toBe("https://storage.homodgcat.wiki/bundle.tar.zst");
  });

  it("interpolates named placeholders and preserves unknown tokens", () => {
    expect(
      formatMessage("Showing {start}-{end} of {total}", { start: 1, end: 20, total: 42 }),
    ).toBe("Showing 1-20 of 42");
    expect(formatMessage("Keep {missing} intact", { other: 1 })).toBe("Keep {missing} intact");
    expect(formatMessage("Plain text")).toBe("Plain text");
  });
});

describe("ThemeState", () => {
  it("toggles between system and explicit dark preference in non-browser mode", () => {
    const state = new ThemeState();
    expect(state.preference).toBe("system");
    expect(state.resolved).toBe("light");
    state.toggle();
    expect(state.preference).toBe("dark");
    expect(state.resolved).toBe("dark");
    state.toggle();
    expect(state.preference).toBe("system");
    expect(state.resolved).toBe("light");
    state.dispose();
  });
});
