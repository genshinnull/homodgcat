import { describe, expect, it } from "vitest";

import type { SearchHit } from "@/generated/types";
import {
  buildChannelNavUrl,
  buildDocKeysHelperUrl,
  buildHelperUrl,
  buildTextSearchUrl,
  countActiveAdvancedFilters,
  createDefaultSearchState,
  withClearedDialogueFilters,
} from "@/lib/search-url";
import { visibleDataSources } from "@/lib/sources";

describe("sources", () => {
  it("filters beta-only credits when hasBeta is false", () => {
    expect(visibleDataSources(true).map((s) => s.id)).toEqual([
      "animeGameData",
      "genshinBetasData",
      "yuanShenResources",
      "animeBook",
    ]);
    expect(visibleDataSources(false).map((s) => s.id)).toEqual([
      "animeGameData",
      "genshinBetasData",
    ]);
  });
});

describe("search-url", () => {
  it("builds minimal canonical URLs for default and filtered text searches", () => {
    expect(buildTextSearchUrl(createDefaultSearchState())).toBe("/text");
    expect(
      buildTextSearchUrl(createDefaultSearchState({ changelog: "all" }), { changelogMode: true }),
    ).toBe("/changelog/text");

    const url = buildTextSearchUrl(
      createDefaultSearchState({
        channel: "BETA",
        locale: "EN",
        secondary_locale: "CHS",
        q: "Frostmoon",
        operator: "or",
        include_history: true,
        text_sources: ["TextMap", "Readable"],
        ref_kinds: ["dialogue", "excel"],
        speaker_name: "Paimon",
        excel_filename: "AvatarExcelConfigData",
        sort: "oldest",
        page: 2,
      }),
    );
    expect(url).toContain("channel=BETA");
    expect(url).toContain("locale=EN");
    expect(url).toContain("secondary=1");
    expect(url).toContain("q=Frostmoon");
    expect(url).toContain("op=or");
    expect(url).toContain("history=1");
    expect(url).toContain("refs=excel");
    expect(url).not.toContain("speaker=");
    expect(url).not.toContain("dialogue");
    expect(url).toContain("excel=AvatarExcelConfigData");
    expect(url).toContain("page=2");
  });

  it("omits relevance sort when query is empty and enforces changelog mode rules", () => {
    expect(buildTextSearchUrl(createDefaultSearchState({ sort: "relevance" }))).toBe("/text");

    const clUrl = buildTextSearchUrl(
      createDefaultSearchState({ mode: "key", key: "123", changelog: "modified" }),
      { changelogMode: true },
    );
    expect(clUrl).toBe("/changelog/text?change=modified");
  });

  it("propagates channel and optional EN locale on supported routes", () => {
    expect(buildChannelNavUrl("/text", "BETA")).toBe("/text?channel=BETA");
    expect(buildChannelNavUrl("/changelog/text", "BETA")).toBe("/changelog/text?channel=BETA");
    expect(buildChannelNavUrl("/dialogue", "BETA")).toBe("/dialogue");
    expect(buildChannelNavUrl("/changelog/dialogue", "BETA")).toBe("/changelog/dialogue");
    expect(buildChannelNavUrl("/text", "REL")).toBe("/text");
    expect(buildChannelNavUrl("/text", "REL", "EN")).toBe("/text?locale=EN");
    expect(buildChannelNavUrl("/excel", "BETA", "EN")).toBe("/excel?channel=BETA&locale=EN");
    expect(buildChannelNavUrl("/changelog/excel", "BETA", "EN")).toBe(
      "/changelog/excel?channel=BETA&locale=EN",
    );
    expect(buildChannelNavUrl("/changelog", "BETA", "EN")).toBe(
      "/changelog?channel=BETA&locale=EN",
    );
    expect(buildChannelNavUrl("/text", "REL", "CHS")).toBe("/text");
    expect(buildChannelNavUrl("/", "REL", "EN")).toBe("/");
  });

  it("counts active advanced filters and builds versioned helper URLs", () => {
    const state = createDefaultSearchState({
      text_sources: ["Readable"],
      first_seen_min: "5.0",
      speaker_name: "Columbina",
    });
    expect(countActiveAdvancedFilters(state)).toBe(3);
    expect(countActiveAdvancedFilters(withClearedDialogueFilters(state))).toBe(2);

    const helper = buildHelperUrl(
      "/_internal/autocomplete/speakers",
      { q: "Paimon", limit: 10 },
      "dbca4e71",
    );
    expect(helper).toBe("/_internal/autocomplete/speakers?q=Paimon&limit=10&v=dbca4e71");

    const hit: SearchHit = {
      doc_id: 99,
      locale: "CHS",
      text_source: "TextMap",
      text: "hello",
      rubies: [],
      score: 1,
      value_first_seen: "7.2",
      in_latest_rel: true,
      in_latest_beta: true,
      total_key_count: 12,
      keys: [],
      change: { kind: "modified", old_doc_id: 77 },
    };
    const docUrl = buildDocKeysHelperUrl(
      hit,
      createDefaultSearchState({ changelog: "all", secondary_locale: "EN" }),
      "dbca4e71",
      5,
    );
    expect(docUrl).toContain("doc_id=99");
    expect(docUrl).toContain("change=all");
    expect(docUrl).toContain("change_kind=modified");
    expect(docUrl).toContain("old_doc_id=77");
    expect(docUrl).not.toContain("secondary=");
    expect(docUrl).toContain("limit=50");
    expect(docUrl).toContain("offset=5");
    expect(docUrl).toContain("v=dbca4e71");
  });
});
