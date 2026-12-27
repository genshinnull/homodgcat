import { it } from "vitest";

import { loadMessages } from "@/lib/i18n.svelte.ts";
import { formatLaggingTextSource, laggingTextSources, visibleDataSources } from "@/lib/sources.ts";
import { same } from "@/test-helpers.ts";

const eff = (s: string) => {
  const [textmap = "", readable = "", subtitle = ""] = s.split(" ");
  return { textmap, readable, subtitle };
};
const mkB = (lr: string, lb: string | null, rel: string, beta: string | null) =>
  Object.assign({
    latest_rel: lr,
    latest_beta: lb,
    effective_latest: { rel: eff(rel), beta: beta ? eff(beta) : null },
  });

it("filters credits and reports/formats lagging text sources", async () => {
  same([visibleDataSources(true).length, visibleDataSources(false).length], [4, 2]);
  const b1 = mkB("7.3", "7.3.50", "7.3 7.3 7.2", "7.3.50 7.3 7.2");
  const [relLag, betaLag] = [laggingTextSources(b1, "REL"), laggingTextSources(b1, "BETA")];
  same(relLag, [{ source: "Subtitle", version: "7.2" }]);
  same(betaLag, [
    { source: "Readable", version: "7.3" },
    { source: "Subtitle", version: "7.2" },
  ]);
  const b2 = mkB("7.3", "7.3.51", "7.3 7.3 7.3", "7.3.51 7.3.50 7.3");
  const intra = laggingTextSources(b2, "BETA");
  same(intra, [
    { source: "Readable", version: "7.3.50" },
    { source: "Subtitle", version: "7.3" },
  ]);
  const [enM, zhM] = await Promise.all([loadMessages("en"), loadMessages("zh-Hans")]);
  const [en, zh] = [enM.search.filters, zhM.search.filters];
  const fmt = (x: (typeof relLag)[0], m: typeof en) =>
    formatLaggingTextSource(x, m.textSourceLabels, m.sourceLagItem);
  same([fmt(relLag[0]!, en), fmt(betaLag[0]!, en)], ["Subtitle at 7.2", "Readable at 7.3"]);
  const zhOut = [fmt(betaLag[0]!, zh), fmt(betaLag[1]!, zh), fmt(intra[0]!, zh)];
  same(zhOut, ["阅读物为 7.3", "字幕为 7.2", "阅读物为 7.3.50"]);
  const synced = mkB("7.3", null, "7.3 7.3 7.3", null);
  same([laggingTextSources(synced, "REL"), laggingTextSources(synced, "BETA")], [[], []]);
});
