import { describe, expect, it } from "vitest";

import {
  buildChannelRetryUrl,
  buildNotFoundSectionLink,
  canRetryChannelOnPath,
  formatNotFoundChannelMessage,
  isDialogueNotFoundPath,
  resolveNotFoundChannelSwitch,
} from "./not-found.ts";

const FULL_BUNDLE = {
  has_beta: true,
  has_rel_dialogue: true,
  has_beta_dialogue: true,
};

const DEGRADED_BETA_DIALOGUE_BUNDLE = {
  has_beta: true,
  has_rel_dialogue: true,
  has_beta_dialogue: false,
};

const BETA_ONLY_DIALOGUE_BUNDLE = {
  has_beta: true,
  has_rel_dialogue: false,
  has_beta_dialogue: true,
};

const NO_DIALOGUE_BUNDLE = {
  has_beta: true,
  has_rel_dialogue: false,
  has_beta_dialogue: false,
};

const REL_ONLY_BUNDLE = {
  has_beta: false,
  has_rel_dialogue: true,
  has_beta_dialogue: false,
};

describe("not-found helpers", () => {
  it("detects dialogue paths accurately", () => {
    expect(isDialogueNotFoundPath("/dialogue")).toBe(true);
    expect(isDialogueNotFoundPath("/dialogue/?channel=bogus")).toBe(true);
    expect(isDialogueNotFoundPath("/dialogue#section")).toBe(true);
    expect(isDialogueNotFoundPath("/dialogue/chapters/10?channel=bogus#top")).toBe(true);
    expect(isDialogueNotFoundPath("/changelog/dialogue?channel=bogus")).toBe(true);
    expect(isDialogueNotFoundPath("/changelog/dialogue/?channel=bogus#top")).toBe(true);
    expect(isDialogueNotFoundPath("/changelog/text")).toBe(false);
    expect(isDialogueNotFoundPath("/excel/AvatarExcelConfigData")).toBe(false);
    expect(isDialogueNotFoundPath("/dialogue-extra")).toBe(false);
  });

  it("rewrites channel query parameter while preserving other params, hashes, and safe paths", () => {
    expect(buildChannelRetryUrl("/text?channel=bogus&q=paimon&locale=EN", "REL")).toBe(
      "/text?q=paimon&locale=EN",
    );
    expect(buildChannelRetryUrl("/text?channel=bogus&q=paimon", "BETA")).toBe(
      "/text?channel=BETA&q=paimon",
    );
    expect(buildChannelRetryUrl("/text?channel=bogus&q=paimon#s1", "REL")).toBe(
      "/text?q=paimon#s1",
    );
    expect(buildChannelRetryUrl("/text?channel=bogus&q=paimon#s1", "BETA")).toBe(
      "/text?channel=BETA&q=paimon#s1",
    );
    expect(buildChannelRetryUrl("/text?channel=a&channel=b&q=1", "REL")).toBe("/text?q=1");
    expect(buildChannelRetryUrl("/text?channel=a&channel=b&q=1", "BETA")).toBe(
      "/text?channel=BETA&q=1",
    );
    expect(buildChannelRetryUrl("/?channel=bogus", "REL")).toBe("/");
    expect(buildChannelRetryUrl("/?channel=bogus", "BETA")).toBe("/?channel=BETA");
    expect(buildChannelRetryUrl("//evil.com/foo?channel=bogus", "REL")).toBe("/");
    expect(buildChannelRetryUrl("https://evil.com/foo?channel=bogus", "BETA")).toBe(
      "/?channel=BETA",
    );
    expect(buildChannelRetryUrl("/\\evil.com?channel=bogus", "REL")).toBe("/");
    expect(buildChannelRetryUrl("", "REL")).toBe("/");
  });

  it("checks whether a channel can retry a given path", () => {
    expect(canRetryChannelOnPath("/text?channel=bogus", "BETA", FULL_BUNDLE)).toBe(true);
    expect(canRetryChannelOnPath("/text?channel=bogus", "BETA", REL_ONLY_BUNDLE)).toBe(false);
    expect(canRetryChannelOnPath("/dialogue/chapters/10?channel=bogus", "BETA", FULL_BUNDLE)).toBe(
      true,
    );
    expect(
      canRetryChannelOnPath(
        "/dialogue/chapters/10?channel=bogus",
        "BETA",
        DEGRADED_BETA_DIALOGUE_BUNDLE,
      ),
    ).toBe(false);
    expect(
      canRetryChannelOnPath(
        "/changelog/dialogue/?channel=bogus#top",
        "BETA",
        DEGRADED_BETA_DIALOGUE_BUNDLE,
      ),
    ).toBe(false);
    expect(
      canRetryChannelOnPath(
        "/changelog/dialogue?channel=bogus",
        "REL",
        DEGRADED_BETA_DIALOGUE_BUNDLE,
      ),
    ).toBe(true);
    expect(canRetryChannelOnPath("/dialogue?channel=bogus", "REL", BETA_ONLY_DIALOGUE_BUNDLE)).toBe(
      false,
    );
    expect(
      canRetryChannelOnPath("/dialogue?channel=bogus", "BETA", BETA_ONLY_DIALOGUE_BUNDLE),
    ).toBe(true);
    expect(canRetryChannelOnPath("/dialogue?channel=bogus", "REL", NO_DIALOGUE_BUNDLE)).toBe(false);
    expect(canRetryChannelOnPath("/dialogue?channel=bogus", "BETA", NO_DIALOGUE_BUNDLE)).toBe(
      false,
    );
  });

  it("uses smart retry for cross-channel matches and channel errors, otherwise switches locally", () => {
    expect(
      resolveNotFoundChannelSwitch(
        {
          reason: "excel_file",
          otherChannelMatch: {
            channel: "REL",
            version: "7.3",
            url: "/excel/RelOnly?locale=EN",
            is_diff: false,
          },
          currentUrl: "/excel/RelOnly?channel=BETA&locale=EN",
          bundle: FULL_BUNDLE,
        },
        "REL",
      ),
    ).toEqual({ kind: "navigate", url: "/excel/RelOnly?locale=EN" });

    expect(
      resolveNotFoundChannelSwitch(
        {
          reason: "excel_file",
          otherChannelMatch: null,
          currentUrl: "/excel/NoSuchTable",
          bundle: FULL_BUNDLE,
        },
        "BETA",
      ),
    ).toEqual({ kind: "local", channel: "BETA" });

    expect(
      resolveNotFoundChannelSwitch(
        {
          reason: "channel",
          otherChannelMatch: null,
          currentUrl: "/text?channel=bogus&q=star",
          bundle: FULL_BUNDLE,
        },
        "BETA",
      ),
    ).toEqual({ kind: "navigate", url: "/text?channel=BETA&q=star" });

    expect(
      resolveNotFoundChannelSwitch(
        {
          reason: "channel",
          otherChannelMatch: null,
          currentUrl: "/dialogue?channel=bogus",
          bundle: DEGRADED_BETA_DIALOGUE_BUNDLE,
        },
        "BETA",
      ),
    ).toEqual({ kind: "local", channel: "BETA" });
  });

  it("builds contextual parent section links respecting dialogue availability", () => {
    expect(buildNotFoundSectionLink(null, "REL", "CHS", FULL_BUNDLE)).toBeNull();
    expect(buildNotFoundSectionLink("excel", "BETA", "EN", FULL_BUNDLE)).toEqual({
      section: "excel",
      href: "/excel?channel=BETA&locale=EN",
    });
    expect(buildNotFoundSectionLink("changelog", "REL", "CHS", FULL_BUNDLE)).toEqual({
      section: "changelog",
      href: "/changelog",
    });
    expect(
      buildNotFoundSectionLink("dialogue", "BETA", "EN", DEGRADED_BETA_DIALOGUE_BUNDLE),
    ).toEqual({
      section: "dialogue",
      href: "/dialogue?locale=EN",
    });
    expect(buildNotFoundSectionLink("dialogue", "REL", "EN", BETA_ONLY_DIALOGUE_BUNDLE)).toEqual({
      section: "dialogue",
      href: "/dialogue?channel=BETA&locale=EN",
    });
  });

  it("formats channel labels with consistent CJK and English spacing", () => {
    expect(
      formatNotFoundChannelMessage(
        "在{channel} 中未找到 Excel 数据表“{id}”。",
        "zh-Hans",
        "正式服",
        "7.3",
        { id: "Foo" },
      ),
    ).toBe("在正式服 7.3 中未找到 Excel 数据表“Foo”。");
    expect(
      formatNotFoundChannelMessage(
        "在{channel} 中未找到 Excel 数据表“{id}”。",
        "zh-Hans",
        "正式服",
        null,
        { id: "Foo" },
      ),
    ).toBe("在正式服中未找到 Excel 数据表“Foo”。");
    expect(
      formatNotFoundChannelMessage("可在{channel} 中查看", "zh-Hans", "测试服", "7.3.50"),
    ).toBe("可在测试服 7.3.50 中查看");
    expect(formatNotFoundChannelMessage("可在{channel} 中查看", "zh-Hans", "测试服", null)).toBe(
      "可在测试服中查看",
    );
    expect(
      formatNotFoundChannelMessage(
        "Chapter #{id} was not found in {channel} dialogue data.",
        "en",
        "REL",
        "7.3",
        { id: "10" },
      ),
    ).toBe("Chapter #10 was not found in REL 7.3 dialogue data.");
    expect(
      formatNotFoundChannelMessage(
        "Chapter #{id} was not found in {channel} dialogue data.",
        "en",
        "REL",
        null,
        { id: "10" },
      ),
    ).toBe("Chapter #10 was not found in REL dialogue data.");
  });
});
