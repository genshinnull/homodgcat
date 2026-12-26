import type { BundleInfo } from "@/generated/types";
import { formatMessage } from "@/lib/i18n.svelte.ts";
import type { Channel, TextSource } from "@/lib/search-url.ts";

const DATA_SOURCES = [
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
] as const;

export const visibleDataSources = (hasBeta: boolean) =>
  hasBeta ? DATA_SOURCES : DATA_SOURCES.filter((src) => !src.betaOnly);

export function laggingTextSources(
  bundle: Pick<BundleInfo, "latest_rel" | "latest_beta" | "effective_latest">,
  channel: Channel,
): readonly { readonly source: TextSource; readonly version: string }[] {
  const latest = channel === "BETA" ? bundle.latest_beta : bundle.latest_rel;
  const eff = channel === "BETA" ? bundle.effective_latest.beta : bundle.effective_latest.rel;
  if (!latest || !eff) return [];
  return (
    [
      ["TextMap", eff.textmap],
      ["Readable", eff.readable],
      ["Subtitle", eff.subtitle],
    ] as const
  ).flatMap(([source, version]) => (version && version !== latest ? [{ source, version }] : []));
}

export const formatLaggingTextSource = (
  item: { readonly source: TextSource; readonly version: string },
  sourceLabels: Readonly<Record<TextSource, string>>,
  itemTemplate: string,
): string =>
  formatMessage(itemTemplate, { source: sourceLabels[item.source], version: item.version });
