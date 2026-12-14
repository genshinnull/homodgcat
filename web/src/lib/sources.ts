import type { BundleInfo } from "@/generated/types";
import { formatMessage } from "@/lib/i18n.svelte.ts";
import type { Channel, TextSource } from "@/lib/search-url.ts";

type DataSourceId = "animeGameData" | "genshinBetasData" | "yuanShenResources" | "animeBook";

interface DataSourceCredit {
  readonly id: DataSourceId;
  readonly name: string;
  readonly url: string;
  readonly betaOnly: boolean;
}

interface LaggingTextSource {
  readonly source: TextSource;
  readonly version: string;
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

export function laggingTextSources(
  bundle: Pick<BundleInfo, "latest_rel" | "latest_beta" | "effective_latest">,
  channel: Channel,
): readonly LaggingTextSource[] {
  const channelLatest = channel === "BETA" ? bundle.latest_beta : bundle.latest_rel;
  const effective = channel === "BETA" ? bundle.effective_latest.beta : bundle.effective_latest.rel;
  if (channelLatest === null || effective === null || effective === undefined) {
    return [];
  }
  const pairs: readonly (readonly [TextSource, string | null | undefined])[] = [
    ["TextMap", effective.textmap],
    ["Readable", effective.readable],
    ["Subtitle", effective.subtitle],
  ];
  const lagging: LaggingTextSource[] = [];
  for (const [source, version] of pairs) {
    if (version !== null && version !== undefined && version !== channelLatest) {
      lagging.push({ source, version });
    }
  }
  return lagging;
}

export function formatLaggingTextSource(
  item: LaggingTextSource,
  sourceLabels: Readonly<Record<TextSource, string>>,
  itemTemplate: string,
): string {
  return formatMessage(itemTemplate, {
    source: sourceLabels[item.source],
    version: item.version,
  });
}
