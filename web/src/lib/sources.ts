import type { BundleInfo } from "@/generated/types";
import { formatMessage } from "@/lib/i18n.svelte.ts";
import type { Channel, TextSource } from "@/lib/search-url.ts";

const DATA_SOURCES = (
  [
    ["animeGameData", "AnimeGameData", "https://github.com/DimbreathBot/AnimeGameData", false],
    [
      "genshinBetasData",
      "GenshinBetasData",
      "https://github.com/nairieberry/GenshinBetasData/tree/master",
      false,
    ],
    [
      "yuanShenResources",
      "YuanShenResources",
      "https://gitlab.com/GuraFoundation/YuanShenResources",
      true,
    ],
    ["animeBook", "anime-book", "https://gitlab.com/R4nggaa/anime-book", true],
  ] as const
).map(([id, name, url, betaOnly]) => ({ id, name, url, betaOnly }));
export const visibleDataSources = (hasBeta: boolean) =>
  hasBeta ? DATA_SOURCES : DATA_SOURCES.filter((src) => !src.betaOnly);
export function laggingTextSources(
  bundle: Pick<BundleInfo, "latest_rel" | "latest_beta" | "effective_latest">,
  channel: Channel,
): readonly Readonly<{ source: TextSource; version: string }>[] {
  const latest = channel === "BETA" ? bundle.latest_beta : bundle.latest_rel;
  const eff = channel === "BETA" ? bundle.effective_latest.beta : bundle.effective_latest.rel;
  if (!latest || !eff) return [];
  const rows = [
    ["TextMap", eff.textmap],
    ["Readable", eff.readable],
    ["Subtitle", eff.subtitle],
  ] as const;
  return rows.flatMap(([source, version]) =>
    version && version !== latest ? [{ source, version }] : [],
  );
}
export const formatLaggingTextSource = (
  item: Readonly<{ source: TextSource; version: string }>,
  sourceLabels: Readonly<Record<TextSource, string>>,
  itemTemplate: string,
) => formatMessage(itemTemplate, { source: sourceLabels[item.source], version: item.version });
