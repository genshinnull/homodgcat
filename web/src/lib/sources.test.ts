import { describe, expect, it } from "vitest";

import { getMessages } from "@/lib/i18n.svelte.ts";
import { formatLaggingTextSource, laggingTextSources, visibleDataSources } from "@/lib/sources.ts";

describe("sources helpers", () => {
  it("filters beta data source credits when beta is absent", () => {
    expect(visibleDataSources(true)).toHaveLength(4);
    expect(visibleDataSources(false)).toHaveLength(2);
  });

  it("reports lagging text sources only when effective versions differ from channel latest", () => {
    const bundle = {
      latest_rel: "7.3",
      latest_beta: "7.3.50",
      effective_latest: {
        rel: { textmap: "7.3", readable: "7.3", subtitle: "7.2" },
        beta: { textmap: "7.3.50", readable: "7.3", subtitle: "7.2" },
      },
    };

    const relLagging = laggingTextSources(bundle, "REL");
    expect(relLagging).toEqual([{ source: "Subtitle", version: "7.2" }]);

    const betaLagging = laggingTextSources(bundle, "BETA");
    expect(betaLagging).toEqual([
      { source: "Readable", version: "7.3" },
      { source: "Subtitle", version: "7.2" },
    ]);

    const en = getMessages("en");
    const zh = getMessages("zh-Hans");
    expect(
      formatLaggingTextSource(
        relLagging[0]!,
        en.search.filters.textSourceLabels,
        en.search.filters.sourceLagItem,
      ),
    ).toBe("Subtitle at 7.2");
    expect(
      formatLaggingTextSource(
        betaLagging[0]!,
        en.search.filters.textSourceLabels,
        en.search.filters.sourceLagItem,
      ),
    ).toBe("Readable at 7.3");
    expect(
      formatLaggingTextSource(
        betaLagging[0]!,
        zh.search.filters.textSourceLabels,
        zh.search.filters.sourceLagItem,
      ),
    ).toBe("阅读物为 7.3");
    expect(
      formatLaggingTextSource(
        betaLagging[1]!,
        zh.search.filters.textSourceLabels,
        zh.search.filters.sourceLagItem,
      ),
    ).toBe("字幕为 7.2");

    const betaIntraLag = laggingTextSources(
      {
        latest_rel: "7.3",
        latest_beta: "7.3.51",
        effective_latest: {
          rel: { textmap: "7.3", readable: "7.3", subtitle: "7.3" },
          beta: { textmap: "7.3.51", readable: "7.3.50", subtitle: "7.3" },
        },
      },
      "BETA",
    );
    expect(betaIntraLag).toEqual([
      { source: "Readable", version: "7.3.50" },
      { source: "Subtitle", version: "7.3" },
    ]);
    expect(
      formatLaggingTextSource(
        betaIntraLag[0]!,
        zh.search.filters.textSourceLabels,
        zh.search.filters.sourceLagItem,
      ),
    ).toBe("阅读物为 7.3.50");
  });

  it("returns empty when all sources match channel latest or channel is unavailable", () => {
    const synced = {
      latest_rel: "7.3",
      latest_beta: null,
      effective_latest: {
        rel: { textmap: "7.3", readable: "7.3", subtitle: "7.3" },
        beta: null,
      },
    };

    expect(laggingTextSources(synced, "REL")).toEqual([]);
    expect(laggingTextSources(synced, "BETA")).toEqual([]);
  });
});
