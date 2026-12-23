import { describe, expect, it } from "vitest";

import type { SearchHit, VersionOption } from "@/generated/types";
import {
  buildChannelNavUrl,
  buildDocKeysHelperUrl,
  buildHelperUrl,
  buildTextSearchUrl,
  channelHasDialogue,
  countActiveAdvancedFilters,
  createDefaultSearchState,
  switchTextSearchChannel,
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
    expect(createDefaultSearchState().limit).toBe(50);
    expect(buildTextSearchUrl(createDefaultSearchState())).toBe("/text");
    expect(buildTextSearchUrl(createDefaultSearchState({ limit: 25 }))).toBe("/text?limit=25");
    expect(buildTextSearchUrl(createDefaultSearchState({ limit: 100 }))).toBe("/text?limit=100");
    expect(
      buildTextSearchUrl(createDefaultSearchState({ changelog: "all" }), { changelogMode: true }),
    ).toBe("/changelog/text");

    const betaWithDialogueUrl = buildTextSearchUrl(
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
    expect(betaWithDialogueUrl).toContain("channel=BETA");
    expect(betaWithDialogueUrl).toContain("locale=EN");
    expect(betaWithDialogueUrl).toContain("secondary=1");
    expect(betaWithDialogueUrl).toContain("q=Frostmoon");
    expect(betaWithDialogueUrl).toContain("op=or");
    expect(betaWithDialogueUrl).toContain("history=1");
    expect(betaWithDialogueUrl).toContain("refs=dialogue%2Cexcel");
    expect(betaWithDialogueUrl).toContain("speaker=Paimon");
    expect(betaWithDialogueUrl).toContain("excel=AvatarExcelConfigData");
    expect(betaWithDialogueUrl).toContain("page=2");

    const degradedBetaUrl = buildTextSearchUrl(
      createDefaultSearchState({
        channel: "BETA",
        ref_kinds: ["dialogue", "excel"],
        speaker_name: "Paimon",
        collection_id: "quest:306",
      }),
      { hasChannelDialogue: false },
    );
    expect(degradedBetaUrl).toContain("channel=BETA");
    expect(degradedBetaUrl).toContain("refs=excel");
    expect(degradedBetaUrl).not.toContain("speaker=");
    expect(degradedBetaUrl).not.toContain("collection=");
    expect(degradedBetaUrl).not.toContain("dialogue");
  });

  it("checks per-channel dialogue availability and switches text search channel safely", () => {
    const dualBundle = { has_rel_dialogue: true, has_beta_dialogue: true };
    const relOnlyBundle = { has_rel_dialogue: true, has_beta_dialogue: false };
    const betaOnlyBundle = { has_rel_dialogue: false, has_beta_dialogue: true };
    const versions: readonly VersionOption[] = [
      { label: "7.2", channel: "REL" },
      { label: "7.3", channel: "REL" },
      { label: "7.3.50", channel: "BETA" },
    ];

    expect(channelHasDialogue(dualBundle, "REL")).toBe(true);
    expect(channelHasDialogue(dualBundle, "BETA")).toBe(true);
    expect(channelHasDialogue(relOnlyBundle, "BETA")).toBe(false);
    expect(channelHasDialogue(betaOnlyBundle, "REL")).toBe(false);

    const relState = createDefaultSearchState({
      channel: "REL",
      speaker_name: "Paimon",
      collection_id: "quest:306",
      ref_kinds: ["dialogue"],
      page: 3,
    });
    const toDualBeta = switchTextSearchChannel(relState, "BETA", { versions, bundle: dualBundle });
    expect(toDualBeta.channel).toBe("BETA");
    expect(toDualBeta.page).toBe(1);
    expect(toDualBeta.speaker_name).toBe("Paimon");
    expect(toDualBeta.collection_id).toBe("quest:306");
    expect(toDualBeta.ref_kinds).toEqual(["dialogue"]);

    const toDegradedBeta = switchTextSearchChannel(relState, "BETA", {
      versions,
      bundle: relOnlyBundle,
    });
    expect(toDegradedBeta.channel).toBe("BETA");
    expect(toDegradedBeta.speaker_name).toBeNull();
    expect(toDegradedBeta.collection_id).toBeNull();
    expect(toDegradedBeta.ref_kinds).toEqual([]);

    const betaState = createDefaultSearchState({
      channel: "BETA",
      first_seen_min: "7.3.50",
      first_seen_max: "7.3",
      speaker_name: "Columbina",
      ref_kinds: ["dialogue"],
      page: 4,
    });
    const toDualRel = switchTextSearchChannel(betaState, "REL", { versions, bundle: dualBundle });
    expect(toDualRel.channel).toBe("REL");
    expect(toDualRel.page).toBe(1);
    expect(toDualRel.first_seen_min).toBeNull();
    expect(toDualRel.first_seen_max).toBe("7.3");
    expect(toDualRel.speaker_name).toBe("Columbina");
    expect(toDualRel.ref_kinds).toEqual(["dialogue"]);

    const toDegradedRel = switchTextSearchChannel(betaState, "REL", {
      versions,
      bundle: betaOnlyBundle,
    });
    expect(toDegradedRel.first_seen_min).toBeNull();
    expect(toDegradedRel.speaker_name).toBeNull();
    expect(toDegradedRel.ref_kinds).toEqual([]);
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
    expect(buildChannelNavUrl("/dialogue", "BETA")).toBe("/dialogue?channel=BETA");
    expect(buildChannelNavUrl("/changelog/dialogue", "BETA")).toBe(
      "/changelog/dialogue?channel=BETA",
    );
    expect(buildChannelNavUrl("/dialogue", "BETA", undefined, { allowBetaDialogue: false })).toBe(
      "/dialogue",
    );
    expect(
      buildChannelNavUrl("/changelog/dialogue", "BETA", undefined, { allowBetaDialogue: false }),
    ).toBe("/changelog/dialogue");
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
    expect(docUrl).toContain("limit=100");
    expect(docUrl).toContain("offset=5");
    expect(docUrl).toContain("v=dbca4e71");

    const betaDocUrlWithDialogue = buildDocKeysHelperUrl(
      hit,
      createDefaultSearchState({
        channel: "BETA",
        speaker_name: "Paimon",
        ref_kinds: ["dialogue"],
      }),
      "dbca4e71",
      0,
      50,
      true,
    );
    expect(betaDocUrlWithDialogue).toContain("channel=BETA");
    expect(betaDocUrlWithDialogue).toContain("speaker=Paimon");
    expect(betaDocUrlWithDialogue).toContain("refs=dialogue");

    const betaDocUrlWithoutDialogue = buildDocKeysHelperUrl(
      hit,
      createDefaultSearchState({
        channel: "BETA",
        speaker_name: "Paimon",
        ref_kinds: ["dialogue"],
      }),
      "dbca4e71",
      0,
      50,
      false,
    );
    expect(betaDocUrlWithoutDialogue).toContain("channel=BETA");
    expect(betaDocUrlWithoutDialogue).not.toContain("speaker=");
    expect(betaDocUrlWithoutDialogue).not.toContain("refs=");
  });
});
