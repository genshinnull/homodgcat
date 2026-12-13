import { EXTENDED_EXCEL_GLOSSARY_GROUPS } from "@/lib/excel-glossary-data.ts";
import type { UiLang } from "@/lib/i18n.svelte.ts";

export interface ExcelGlossaryEntry {
  readonly en: string;
  readonly zh: string;
  readonly enAliases: readonly string[];
  readonly zhAliases: readonly string[];
}

interface PrefixGlossaryRule {
  readonly prefix: string;
  readonly excludePrefixes?: readonly string[];
  readonly entry: ExcelGlossaryEntry;
}

const ENTRY_PROUD_SKILL: ExcelGlossaryEntry = {
  en: "Character Talents & Passives",
  zh: "角色天赋与固有天赋",
  enAliases: ["Talents", "Passives", "Skill Scaling"],
  zhAliases: ["天赋", "固有天赋", "技能倍率"],
};

const ENTRY_AVATAR_SKILL: ExcelGlossaryEntry = {
  en: "Character Skills & Bursts",
  zh: "角色技能",
  enAliases: ["Elemental Skill", "Elemental Burst", "Combat Talents"],
  zhAliases: ["元素战技", "元素爆发", "战斗天赋"],
};

const ENTRY_AVATAR_TALENT: ExcelGlossaryEntry = {
  en: "Constellations",
  zh: "命之座",
  enAliases: ["Stella Fortuna", "Avatar Talents"],
  zhAliases: ["命座", "星辰"],
};

const ENTRY_AVATAR: ExcelGlossaryEntry = {
  en: "Characters & Cosmetics",
  zh: "角色与装扮",
  enAliases: ["Characters", "Outfits", "Wind Gliders", "Skins", "Weapon Skins", "Witch's Homework"],
  zhAliases: ["角色", "装扮", "风之翼", "幻形武器", "魔女的课业"],
};

const ENTRY_FETTERS: ExcelGlossaryEntry = {
  en: "Character Voice-Overs",
  zh: "角色语音",
  enAliases: ["Voice-Overs", "Voice Lines", "Fetters"],
  zhAliases: ["语音", "好感语音"],
};

const ENTRY_FETTER_STORIES: ExcelGlossaryEntry = {
  en: "Character Stories & Profile",
  zh: "角色故事与资料",
  enAliases: ["Character Lore", "Character Bio", "Voice Actors"],
  zhAliases: ["角色故事", "角色资料", "配音"],
};

const ENTRY_WEAPON: ExcelGlossaryEntry = {
  en: "Weapons",
  zh: "武器",
  enAliases: ["Weapon Lore", "Armory"],
  zhAliases: ["武器故事", "武器图鉴"],
};

const ENTRY_EQUIP_AFFIX: ExcelGlossaryEntry = {
  en: "Weapon Passives & Artifact Set Bonuses",
  zh: "武器特效与圣遗物套装效果",
  enAliases: ["Equip Affixes", "Refinement Effects", "Set Bonuses"],
  zhAliases: ["精炼效果", "套装效果", "装备词缀"],
};

const ENTRY_RELIQUARY: ExcelGlossaryEntry = {
  en: "Artifacts",
  zh: "圣遗物",
  enAliases: ["Artifact Pieces", "Reliquary", "Mystic Offering"],
  zhAliases: ["圣遗物套装", "还圣奥迹", "圣遗物方案"],
};

const ENTRY_MATERIAL: ExcelGlossaryEntry = {
  en: "Items & Materials",
  zh: "道具与材料",
  enAliases: ["Materials", "Inventory", "Item Sources", "Archive: Materials"],
  zhAliases: ["材料", "背包物品", "获取途径", "物产志"],
};

const ENTRY_NPC: ExcelGlossaryEntry = {
  en: "NPCs",
  zh: "NPC",
  enAliases: ["Non-Player Characters", "NPC Names"],
  zhAliases: ["非玩家角色", "角色名录"],
};

const ENTRY_MONSTER: ExcelGlossaryEntry = {
  en: "Monsters & Enemies",
  zh: "魔物与敌人",
  enAliases: ["Enemies", "Bosses", "Local Legends", "Enemy Titles"],
  zhAliases: ["怪物", "敌人", "强敌", "地方传奇"],
};

const ENTRY_QUEST: ExcelGlossaryEntry = {
  en: "Quests, Chapters & Story Quests",
  zh: "任务、章节与传说任务",
  enAliases: ["Quests", "Archon Quests", "World Quests", "Story Quests", "Chapters"],
  zhAliases: ["主线任务", "魔神任务", "世界任务", "传说任务", "章节"],
};

const ENTRY_COOP: ExcelGlossaryEntry = {
  en: "Hangout Events",
  zh: "邀约事件",
  enAliases: ["Hangouts", "Hangout Endings"],
  zhAliases: ["邀约", "邀约结局"],
};

const ENTRY_DAILY: ExcelGlossaryEntry = {
  en: "Daily Commissions & Random Events",
  zh: "每日委托与突发事件",
  enAliases: ["Commissions", "Daily Tasks", "Random Events"],
  zhAliases: ["每日委托", "委托任务", "突发事件"],
};

const ENTRY_ANECDOTE: ExcelGlossaryEntry = {
  en: "Travelers' Tales",
  zh: "游逸旅闻",
  enAliases: ["Anecdotes", "Character Encounters"],
  zhAliases: ["逸闻", "旅闻"],
};

const ENTRY_ACHIEVEMENT: ExcelGlossaryEntry = {
  en: "Achievements",
  zh: "成就",
  enAliases: ["Wonders of the World", "Achievement Series"],
  zhAliases: ["天地万象", "成就合辑"],
};

const ENTRY_DUNGEON: ExcelGlossaryEntry = {
  en: "Domains & Challenges",
  zh: "秘境与挑战",
  enAliases: ["Domains", "Dungeons", "Trounce Domains"],
  zhAliases: ["秘境", "副本", "征讨领域"],
};

const ENTRY_TOWER: ExcelGlossaryEntry = {
  en: "Spiral Abyss",
  zh: "深境螺旋",
  enAliases: ["Abyss", "Blessing of the Abyssal Moon"],
  zhAliases: ["深渊", "渊月祝福"],
};

const ENTRY_ROLE_COMBAT: ExcelGlossaryEntry = {
  en: "Imaginarium Theater & Envisaged Echoes",
  zh: "幻想真境剧诗与绘想游迹",
  enAliases: ["Theater", "Lunar Arcanum", "Envisaged Echoes"],
  zhAliases: ["剧诗", "月谕圣牌", "绘想游迹"],
};

const ENTRY_LEY_LINE: ExcelGlossaryEntry = {
  en: "Stygian Onslaught",
  zh: "幽境危战",
  enAliases: ["Ley Line Challenge", "Endgame Bosses"],
  zhAliases: ["危战", "地脉危战"],
};

const ENTRY_GCG: ExcelGlossaryEntry = {
  en: "Genius Invokation TCG",
  zh: "七圣召唤",
  enAliases: ["TCG", "Cards", "Card Skills", "Invokation"],
  zhAliases: ["卡牌", "行动牌", "牌手"],
};

const ENTRY_HOME_WORLD: ExcelGlossaryEntry = {
  en: "Serenitea Pot",
  zh: "尘歌壶",
  enAliases: ["Teapot", "Furnishings", "Housing", "Spincrystals"],
  zhAliases: ["摆设", "洞天", "套装", "旋曜玉帛"],
};

const ENTRY_MUSIC_GAME: ExcelGlossaryEntry = {
  en: "Repertoire of Myriad Melodies",
  zh: "千音雅集",
  enAliases: ["Rhythm Game", "Music Game", "Scores"],
  zhAliases: ["音游", "乐谱", "演奏"],
};

const ENTRY_BEYOND: ExcelGlossaryEntry = {
  en: "Miliastra Wonderland",
  zh: "千星奇域",
  enAliases: ["Wonderland", "UGC", "Manekin Cosmetics"],
  zhAliases: ["奇域", "星偶装扮", "UGC"],
};

const ENTRY_REPUTATION: ExcelGlossaryEntry = {
  en: "Reputation & Bounties",
  zh: "声望与讨伐悬赏",
  enAliases: ["City Reputation", "Tribal Reputation", "Tribal Chronicles", "Bounties", "Requests"],
  zhAliases: ["城市声望", "部族声望", "部族纪闻", "居民请求", "悬赏"],
};

const ENTRY_INVESTIGATION: ExcelGlossaryEntry = {
  en: "Adventurer Handbook",
  zh: "冒险之证",
  enAliases: ["Handbook", "Experience", "Enemies Tracker"],
  zhAliases: ["见闻", "讨伐", "备战"],
};

const ENTRY_EXPLORATION: ExcelGlossaryEntry = {
  en: "Ley Lines, Offerings & World Exploration",
  zh: "地脉、供奉与探索",
  enAliases: ["Ley Line Outcrops", "Offerings", "Expeditions", "Fishing", "Crimson Wish"],
  zhAliases: ["地脉之花", "供奉", "探索派遣", "钓鱼", "绯红之愿"],
};

const ENTRY_ARCHIVE_BOOKS: ExcelGlossaryEntry = {
  en: "Archive, Books & Wildlife",
  zh: "图鉴、书籍与生物志",
  enAliases: ["Books", "Readables", "Viewpoints", "Geography", "Living Beings", "Glossary"],
  zhAliases: ["书籍", "阅读物", "地理志", "观景点", "生物志", "冒险词典"],
};

const ENTRY_WORLD_MAP: ExcelGlossaryEntry = {
  en: "World Map & Areas",
  zh: "地图与区域",
  enAliases: ["Map", "Regions", "Subareas", "Multi-Layer Map", "Statues"],
  zhAliases: ["大世界区域", "地名", "分层地图", "七天神像"],
};

const ENTRY_GADGET: ExcelGlossaryEntry = {
  en: "World Objects & Mechanisms",
  zh: "场景物件与机关",
  enAliases: ["Scene Objects", "Interactables", "Puzzles", "Mechanisms"],
  zhAliases: ["机关", "交互物件", "谜题"],
};

const ENTRY_WIDGET: ExcelGlossaryEntry = {
  en: "Gadgets",
  zh: "小道具",
  enAliases: ["Equippable Tools", "Tools", "Kamera"],
  zhAliases: ["便携道具", "留影机"],
};

const ENTRY_CRAFTING: ExcelGlossaryEntry = {
  en: "Cooking, Crafting & Forging",
  zh: "烹饪、合成与锻造",
  enAliases: ["Recipes", "Alchemy", "Synthesis", "Processing", "Blacksmith"],
  zhAliases: ["食谱", "合成台", "食材加工", "锻造"],
};

const ENTRY_SHOP: ExcelGlossaryEntry = {
  en: "Shops & Store",
  zh: "商店与商城",
  enAliases: ["Shop Goods", "Paimon's Bargains", "Top-Up", "Welkin"],
  zhAliases: ["商品", "尘辉兑换", "商城", "创世结晶"],
};

const ENTRY_TUTORIAL: ExcelGlossaryEntry = {
  en: "Tutorials & Loading Tips",
  zh: "教程与加载提示",
  enAliases: ["Tutorials", "Hints", "Loading Screens", "System Unlocks"],
  zhAliases: ["教学", "加载提示", "击败提示", "系统解锁"],
};

const ENTRY_UI_STRINGS: ExcelGlossaryEntry = {
  en: "UI Strings & Term Tooltips",
  zh: "界面文本与词条说明",
  enAliases: ["UI Text", "ManualTextMap", "Keyword Tooltips", "Hyperlinks"],
  zhAliases: ["系统界面", "词条解释", "超链接"],
};

const ENTRY_BATTLE_PASS: ExcelGlossaryEntry = {
  en: "Battle Pass & Stellar Reunion",
  zh: "纪行与星之归还",
  enAliases: ["Battle Pass", "Gnostic Hymn", "Returning Players"],
  zhAliases: ["纪行", "珍珠纪行", "星之归还"],
};

const ENTRY_SOCIAL: ExcelGlossaryEntry = {
  en: "Mail, Chat Stickers & Photo Mode",
  zh: "邮件、聊天表情与拍照",
  enAliases: ["Mail", "Paimon's Paintings", "Stickers", "Avatars", "Poses"],
  zhAliases: ["邮件", "派蒙的画作", "表情包", "头像", "拍照动作"],
};

const ENTRY_NEW_ACTIVITY: ExcelGlossaryEntry = {
  en: "Event Framework & Overviews",
  zh: "活动框架与总览",
  enAliases: ["Event Summaries", "Event Objectives", "Event Previews", "Event Tutorials"],
  zhAliases: ["活动简介", "活动目标", "活动入口", "活动教学"],
};

const ENTRY_ACTIVITY: ExcelGlossaryEntry = {
  en: "Limited-Time Events",
  zh: "限时活动玩法",
  enAliases: ["Events", "Event Minigames", "Event Stages"],
  zhAliases: ["限时活动", "活动关卡", "活动玩法"],
};

const EXACT_GLOSSARY: ReadonlyMap<string, ExcelGlossaryEntry> = new Map<string, ExcelGlossaryEntry>(
  [
    ["ProudSkillExcelConfigData", ENTRY_PROUD_SKILL],
    ["AvatarSkillExcelConfigData", ENTRY_AVATAR_SKILL],
    ["AvatarTalentExcelConfigData", ENTRY_AVATAR_TALENT],
    ["FettersExcelConfigData", ENTRY_FETTERS],
    ["FetterStoryExcelConfigData", ENTRY_FETTER_STORIES],
    ["FetterInfoExcelConfigData", ENTRY_FETTER_STORIES],
    ["WeaponExcelConfigData", ENTRY_WEAPON],
    ["EquipAffixExcelConfigData", ENTRY_EQUIP_AFFIX],
    ["MonsterDescribeExcelConfigData", ENTRY_MONSTER],
    ["MonsterTitleExcelConfigData", ENTRY_MONSTER],
    ["MonsterSpecialNameExcelConfigData", ENTRY_MONSTER],
    ["LocalLegendExcelConfigData", ENTRY_MONSTER],
    ["DungeonTeamBuilderExcelConfigData", ENTRY_LEY_LINE],
    ["AvatarTraceEffectExcelConfigData", ENTRY_ROLE_COMBAT],
    ["SpriteTagExcelConfigData", ENTRY_GCG],
    ["HomeworldModuleExcelConfigData", ENTRY_HOME_WORLD],
    ["ActivityArchonAvatarRewardExcelConfigData", ENTRY_NEW_ACTIVITY],
    ["ActivityArchonBannerExcelConfigData", ENTRY_NEW_ACTIVITY],
    ["ActivityBannerExcelConfigData", ENTRY_NEW_ACTIVITY],
    ["ActivityGiveCharacterExcelConfigData", ENTRY_NEW_ACTIVITY],
    ["ActivityShopSheetExcelConfigData", ENTRY_NEW_ACTIVITY],
    ["MainQuestExcelConfigData", ENTRY_QUEST],
    ["QuestExcelConfigData", ENTRY_QUEST],
    ["QuestSummarizationTextExcelConfigData", ENTRY_QUEST],
    ["SubQuestCatalogExcelConfigData", ENTRY_QUEST],
    ["QuestCatalogExcelConfigData", ENTRY_QUEST],
    ["QuestCatalogGuideExcelConfigData", ENTRY_QUEST],
    ["QuestSpecialShowConfigData", ENTRY_QUEST],
    ["QuestReviewTabGroupExcelConfigData", ENTRY_QUEST],
    ["MainQuestFmtQuestRelateExcelConfigData", ENTRY_QUEST],
    ["RandomQuestExcelConfigData", ENTRY_QUEST],
    ["RandomMainQuestExcelConfigData", ENTRY_QUEST],
    ["HandbookQuestGuideExcelConfigData", ENTRY_QUEST],
    ["ChapterExcelConfigData", ENTRY_QUEST],
    ["ChapterChangeExcelConfigData", ENTRY_QUEST],
    ["ChapterMapExcelConfigData", ENTRY_QUEST],
    ["DailyTaskExcelConfigData", ENTRY_DAILY],
    ["RandTaskExcelConfigData", ENTRY_DAILY],
    ["TowerScheduleExcelConfigData", ENTRY_TOWER],
    ["TowerBuffExcelConfigData", ENTRY_TOWER],
    ["TowerSkipFloorExcelConfigData", ENTRY_TOWER],
    ["FurnitureSuiteExcelConfigData", ENTRY_HOME_WORLD],
    ["ExpeditionDataExcelConfigData", ENTRY_EXPLORATION],
    ["FishPoolExcelConfigData", ENTRY_EXPLORATION],
    ["RoutineDetailExcelConfigData", ENTRY_EXPLORATION],
    ["RoutineTypeExcelConfigData", ENTRY_EXPLORATION],
    ["DocumentExcelConfigData", ENTRY_ARCHIVE_BOOKS],
    ["BookSuitExcelConfigData", ENTRY_ARCHIVE_BOOKS],
    ["ViewCodexExcelConfigData", ENTRY_ARCHIVE_BOOKS],
    ["AnimalCodexExcelConfigData", ENTRY_ARCHIVE_BOOKS],
    ["AnimalDescribeExcelConfigData", ENTRY_ARCHIVE_BOOKS],
    ["AdventureGlossaryExcelConfigData", ENTRY_ARCHIVE_BOOKS],
    ["AdventureGlossaryCategoryExcelConfigData", ENTRY_ARCHIVE_BOOKS],
    ["WorldAreaConfigData", ENTRY_WORLD_MAP],
    ["CityConfigData", ENTRY_WORLD_MAP],
    ["PlaceNameConfigData", ENTRY_WORLD_MAP],
    ["MapLayerFloorExcelConfigData", ENTRY_WORLD_MAP],
    ["MapTagDataConfigData", ENTRY_WORLD_MAP],
    ["MapCrossSceneConfigData", ENTRY_WORLD_MAP],
    ["MapQuestBannerExcelConfigData", ENTRY_WORLD_MAP],
    ["CookRecipeExcelConfigData", ENTRY_CRAFTING],
    ["CombineExcelConfigData", ENTRY_CRAFTING],
    ["CompoundExcelConfigData", ENTRY_CRAFTING],
    ["ForgeExcelConfigData", ENTRY_CRAFTING],
    ["PushTipsConfigData", ENTRY_TUTORIAL],
    ["LoadingTipsExcelConfigData", ENTRY_TUTORIAL],
    ["DieTypeTipsExcelConfigData", ENTRY_TUTORIAL],
    ["SystemOpenUIConfigData", ENTRY_TUTORIAL],
    ["ManualTextMapConfigData", ENTRY_UI_STRINGS],
    ["EmbeddedTextMapConfigData", ENTRY_UI_STRINGS],
    ["HyperLinkNameExcelConifgData", ENTRY_UI_STRINGS],
    ["MailExcelConfigData", ENTRY_SOCIAL],
    ["ChatExcelConfigData", ENTRY_SOCIAL],
    ["ProfilePictureExcelConfigData", ENTRY_SOCIAL],
    ["PhotographPosenameExcelConfigData", ENTRY_SOCIAL],
    ["PhotographExpressionExcelConfigData", ENTRY_SOCIAL],
  ],
);

const PREFIX_GLOSSARY: readonly PrefixGlossaryRule[] = [
  { prefix: "Avatar", entry: ENTRY_AVATAR },
  { prefix: "Reliquary", entry: ENTRY_RELIQUARY },
  { prefix: "Material", entry: ENTRY_MATERIAL },
  { prefix: "Npc", entry: ENTRY_NPC },
  { prefix: "PersonalLine", entry: ENTRY_QUEST },
  { prefix: "Coop", excludePrefixes: ["Cooperate"], entry: ENTRY_COOP },
  { prefix: "Anecdote", entry: ENTRY_ANECDOTE },
  { prefix: "Achievement", entry: ENTRY_ACHIEVEMENT },
  { prefix: "Dungeon", entry: ENTRY_DUNGEON },
  { prefix: "RoleCombat", entry: ENTRY_ROLE_COMBAT },
  { prefix: "CharMaster", entry: ENTRY_ROLE_COMBAT },
  { prefix: "LeyLine", entry: ENTRY_LEY_LINE },
  { prefix: "GCG", entry: ENTRY_GCG },
  { prefix: "HomeWorld", entry: ENTRY_HOME_WORLD },
  { prefix: "MusicGame", entry: ENTRY_MUSIC_GAME },
  { prefix: "Beyond", entry: ENTRY_BEYOND },
  { prefix: "Byd", entry: ENTRY_BEYOND },
  { prefix: "Reputation", entry: ENTRY_REPUTATION },
  { prefix: "Tribal", entry: ENTRY_REPUTATION },
  { prefix: "Hunting", entry: ENTRY_REPUTATION },
  { prefix: "Investigation", entry: ENTRY_INVESTIGATION },
  { prefix: "Offering", entry: ENTRY_EXPLORATION },
  { prefix: "Blossom", entry: ENTRY_EXPLORATION },
  { prefix: "Gadget", entry: ENTRY_GADGET },
  { prefix: "Widget", entry: ENTRY_WIDGET },
  { prefix: "Shop", entry: ENTRY_SHOP },
  { prefix: "Product", entry: ENTRY_SHOP },
  { prefix: "Tutorial", entry: ENTRY_TUTORIAL },
  { prefix: "BattlePass", entry: ENTRY_BATTLE_PASS },
  { prefix: "Reunion", entry: ENTRY_BATTLE_PASS },
  { prefix: "Emoji", entry: ENTRY_SOCIAL },
  { prefix: "NewActivity", entry: ENTRY_NEW_ACTIVITY },
  { prefix: "Activity", entry: ENTRY_ACTIVITY },
];

const EXTENDED_EXACT_GLOSSARY: ReadonlyMap<string, ExcelGlossaryEntry> = new Map<
  string,
  ExcelGlossaryEntry
>(
  EXTENDED_EXCEL_GLOSSARY_GROUPS.flatMap((group) =>
    group.files.map((filename) => [filename, group.entry] as const),
  ),
);

const FILENAME_SUFFIXES: readonly string[] = [
  "ExcelConfigData",
  "ExcelConifgData",
  "ConfigData",
  "Data",
];

export function lookupExcelGlossary(filename: string): ExcelGlossaryEntry | null {
  const exact = EXACT_GLOSSARY.get(filename) ?? EXTENDED_EXACT_GLOSSARY.get(filename);
  if (exact !== undefined) {
    return exact;
  }
  for (const rule of PREFIX_GLOSSARY) {
    if (!filename.startsWith(rule.prefix)) {
      continue;
    }
    if (
      rule.excludePrefixes !== undefined &&
      rule.excludePrefixes.some((excluded) => filename.startsWith(excluded))
    ) {
      continue;
    }
    return rule.entry;
  }
  return null;
}

export function getExcelGlossaryLabel(filename: string, lang: UiLang): string | null {
  const entry = lookupExcelGlossary(filename);
  if (entry === null) {
    return null;
  }
  return lang === "zh-Hans" ? entry.zh : entry.en;
}

export function splitExcelFilename(filename: string): readonly [stem: string, suffix: string] {
  for (const suffix of FILENAME_SUFFIXES) {
    if (filename.endsWith(suffix) && filename.length > suffix.length) {
      return [filename.slice(0, -suffix.length), suffix];
    }
  }
  return [filename, ""];
}

export function matchesExcelDirectoryQuery(filename: string, rawQuery: string): boolean {
  const tokens = rawQuery
    .trim()
    .toLowerCase()
    .split(/\s+/)
    .filter((token) => token.length > 0);
  if (tokens.length === 0) {
    return true;
  }
  const entry = lookupExcelGlossary(filename);
  const haystackParts = [filename.toLowerCase()];
  if (entry !== null) {
    haystackParts.push(entry.en.toLowerCase(), entry.zh.toLowerCase());
    for (const alias of entry.enAliases) {
      haystackParts.push(alias.toLowerCase());
    }
    for (const alias of entry.zhAliases) {
      haystackParts.push(alias.toLowerCase());
    }
  }
  const haystack = haystackParts.join("\n");
  return tokens.every((token) => haystack.includes(token));
}

export function formatByteSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) {
    return "0 B";
  }
  if (bytes < 1024) {
    return `${Math.round(bytes)} B`;
  }
  const kb = bytes / 1024;
  if (kb < 1024) {
    return kb >= 100 ? `${Math.round(kb)} KB` : `${kb.toFixed(1)} KB`;
  }
  const mb = kb / 1024;
  return mb >= 100 ? `${Math.round(mb)} MB` : `${mb.toFixed(1)} MB`;
}

export function versionSortKey(version: string | null | undefined): number {
  if (!version) {
    return -1;
  }
  const parts = version.split(".");
  const major = Number.parseInt(parts[0] ?? "0", 10);
  const minor = Number.parseInt(parts[1] ?? "0", 10);
  const patch = parts.length >= 3 ? Number.parseInt(parts[2] ?? "0", 10) : 0;
  if (!Number.isFinite(major) || !Number.isFinite(minor) || !Number.isFinite(patch)) {
    return -1;
  }
  return major * 10_000 + minor * 100 + patch;
}
