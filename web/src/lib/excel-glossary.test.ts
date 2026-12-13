import { describe, expect, it } from "vitest";

import {
  formatByteSize,
  getExcelGlossaryLabel,
  lookupExcelGlossary,
  matchesExcelDirectoryQuery,
  splitExcelFilename,
  versionSortKey,
} from "@/lib/excel-glossary.ts";

describe("excel-glossary", () => {
  it("resolves exact and prefix rules without false-positive collisions", () => {
    expect(getExcelGlossaryLabel("MaterialExcelConfigData", "en")).toBe("Items & Materials");
    expect(getExcelGlossaryLabel("MaterialExcelConfigData", "zh-Hans")).toBe("道具与材料");
    expect(getExcelGlossaryLabel("ReliquaryExcelConfigData", "zh-Hans")).toBe("圣遗物");
    expect(getExcelGlossaryLabel("AvatarSkillExcelConfigData", "en")).toBe(
      "Character Skills & Bursts",
    );
    expect(getExcelGlossaryLabel("AvatarCostumeExcelConfigData", "en")).toBe(
      "Characters & Cosmetics",
    );
    expect(getExcelGlossaryLabel("FettersExcelConfigData", "en")).toBe("Character Voice-Overs");
    expect(getExcelGlossaryLabel("FetterStoryExcelConfigData", "en")).toBe(
      "Character Stories & Profile",
    );
    expect(getExcelGlossaryLabel("CoopPointExcelConfigData", "en")).toBe("Hangout Events");
    expect(getExcelGlossaryLabel("HyperLinkNameExcelConifgData", "en")).toBe(
      "UI Strings & Term Tooltips",
    );
    expect(getExcelGlossaryLabel("BeyondCostumeExcelConfigData", "zh-Hans")).toBe("千星奇域");
    expect(getExcelGlossaryLabel("BydMaterialExcelConfigData", "zh-Hans")).toBe("千星奇域");
  });

  it("maps former prefix-trap event tables to their exact bilingual event names", () => {
    expect(getExcelGlossaryLabel("MonsterChessCardExcelConfigData", "en")).toBe(
      "Exercise Surging Storm",
    );
    expect(getExcelGlossaryLabel("MonsterChessCardExcelConfigData", "zh-Hans")).toBe(
      "强风猛进之述演",
    );
    expect(getExcelGlossaryLabel("TowerDefenseLevelExcelConfigData", "en")).toBe(
      "Operation Stronghold Defense",
    );
    expect(getExcelGlossaryLabel("TowerDefenseLevelExcelConfigData", "zh-Hans")).toBe(
      "据点防卫总动员",
    );
    expect(getExcelGlossaryLabel("CooperateChallengeLevelExcelConfigData", "zh-Hans")).toBe(
      "追想练行",
    );
    expect(getExcelGlossaryLabel("ActivityCooperateChallengeExcelConfigData", "zh-Hans")).toBe(
      "追想练行",
    );
    expect(getExcelGlossaryLabel("QuestAbyssWarLevelExcelConfigData", "en")).toBe(
      "The Rainbow Destined to Burn",
    );
    expect(getExcelGlossaryLabel("DailyStaffCommentsExcelConfigData", "zh-Hans")).toBe("秘闻馆");
    expect(getExcelGlossaryLabel("IntelligenceShopExcelConfigData", "zh-Hans")).toBe("秘闻馆");
    expect(getExcelGlossaryLabel("MusicPartyBubbleExcelConfigData", "en")).toBe(
      "Dance Dance Disco",
    );
    expect(getExcelGlossaryLabel("ActivityLanternRiteV6BattleBuffDataExcelConfigData", "en")).toBe(
      "A Lanternlit Ode to the Silver Moon",
    );
    expect(getExcelGlossaryLabel("ActivityHideAndSeekBasicConfigData", "zh-Hans")).toBe("风行迷踪");
    expect(getExcelGlossaryLabel("DungeonTeamBuilderExcelConfigData", "zh-Hans")).toBe("幽境危战");
    expect(getExcelGlossaryLabel("AnecdoteSLTActivityExcelConfigData", "zh-Hans")).toBe(
      "全域镇卫·逆捍谬罚",
    );
    expect(getExcelGlossaryLabel("FontaineGatherEntryExcelConfigData", "zh-Hans")).toBe(
      "博物通志·水国寻迹",
    );
    expect(getExcelGlossaryLabel("ActivityPhotoUnderseaLevelExcelConfigData", "zh-Hans")).toBe(
      "光影研学·旖旎水界",
    );
    expect(getExcelGlossaryLabel("PartyStageExcelConfigData", "zh-Hans")).toBe("奇逸角技隆隆擂台");
    expect(getExcelGlossaryLabel("InferencePageExcelConfigData", "zh-Hans")).toBe("沉思");
    expect(getExcelGlossaryLabel("ShuffleBoardLevelExcelConfigData", "zh-Hans")).toBe(
      "清夏！乐园？大秘境！",
    );
    expect(getExcelGlossaryLabel("UgcBuffExcelConfigData", "zh-Hans")).toBe("神工天巧·宝录之章");
    expect(lookupExcelGlossary("UnknownHypotheticalTableExcelConfigData")).toBeNull();
  });

  it("splits standard Excel suffixes cleanly", () => {
    expect(splitExcelFilename("MaterialExcelConfigData")).toEqual(["Material", "ExcelConfigData"]);
    expect(splitExcelFilename("ManualTextMapConfigData")).toEqual(["ManualTextMap", "ConfigData"]);
    expect(splitExcelFilename("HyperLinkNameExcelConifgData")).toEqual([
      "HyperLinkName",
      "ExcelConifgData",
    ]);
    expect(splitExcelFilename("CustomData")).toEqual(["Custom", "Data"]);
    expect(splitExcelFilename("Data")).toEqual(["Data", ""]);
  });

  it("matches directory queries across filename, EN labels, and ZH aliases", () => {
    expect(matchesExcelDirectoryQuery("ReliquaryExcelConfigData", "圣遗物")).toBe(true);
    expect(matchesExcelDirectoryQuery("ReliquaryExcelConfigData", "artifact")).toBe(true);
    expect(matchesExcelDirectoryQuery("ProudSkillExcelConfigData", "天赋")).toBe(true);
    expect(matchesExcelDirectoryQuery("MaterialExcelConfigData", "material 背包")).toBe(true);
    expect(matchesExcelDirectoryQuery("MaterialExcelConfigData", "artifact")).toBe(false);
  });

  it("formats byte sizes readably", () => {
    expect(formatByteSize(0)).toBe("0 B");
    expect(formatByteSize(512)).toBe("512 B");
    expect(formatByteSize(4_300)).toBe("4.2 KB");
    expect(formatByteSize(254_000)).toBe("248 KB");
    expect(formatByteSize(14_890_000)).toBe("14.2 MB");
    expect(versionSortKey("1.0")).toBeLessThan(versionSortKey("5.8"));
    expect(versionSortKey("5.8")).toBeLessThan(versionSortKey("7.2"));
    expect(versionSortKey("7.2")).toBeLessThan(versionSortKey("7.2.54"));
    expect(versionSortKey(null)).toBe(-1);
  });
});
