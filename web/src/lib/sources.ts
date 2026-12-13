type DataSourceId = "animeGameData" | "genshinBetasData" | "yuanShenResources" | "animeBook";

interface DataSourceCredit {
  readonly id: DataSourceId;
  readonly name: string;
  readonly url: string;
  readonly betaOnly: boolean;
}

const DATA_SOURCES: readonly DataSourceCredit[] = [
  {
    id: "animeGameData",
    name: "AnimeGameData",
    url: "https://github.com/DimbreathBot/AnimeGameData",
    betaOnly: false,
  },
  {
    id: "genshinBetasData",
    name: "GenshinBetasData",
    url: "https://github.com/nairieberry/GenshinBetasData/tree/master",
    betaOnly: false,
  },
  {
    id: "yuanShenResources",
    name: "YuanShenResources",
    url: "https://gitlab.com/GuraFoundation/YuanShenResources",
    betaOnly: true,
  },
  {
    id: "animeBook",
    name: "anime-book",
    url: "https://gitlab.com/R4nggaa/anime-book",
    betaOnly: true,
  },
];

export function visibleDataSources(hasBeta: boolean): readonly DataSourceCredit[] {
  return hasBeta ? DATA_SOURCES : DATA_SOURCES.filter((src) => !src.betaOnly);
}
