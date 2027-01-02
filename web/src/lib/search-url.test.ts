import { expect, it } from "vitest";

import type { SearchHit } from "@/generated/types";
import * as su from "@/lib/search-url";
import { visibleDataSources } from "@/lib/sources";
import { has, is, lacks, mkVersions, rows, same } from "@/test-helpers.ts";

const st = su.createDefaultSearchState;

it("filters beta credits and builds canonical, filtered, scoped, degraded, and changelog search URLs", () => {
  const vAll = visibleDataSources(true)
    .map((s) => s.id)
    .join(" ");
  is(vAll, "animeGameData genshinBetasData yuanShenResources animeBook");
  expect(visibleDataSources(false).map((s) => s.id)).toEqual(["animeGameData", "genshinBetasData"]);
  is(st().limit, 50);
  is(st().scope, "latest");
  const [u, cl] = [su.buildTextSearchUrl, { changelogMode: true }];
  is(u(st()), "/text");
  is(u(st({ limit: 25 })), "/text?limit=25");
  is(u(st({ limit: 100 })), "/text?limit=100");
  is(u(st({ sort: "relevance" })), "/text");
  is(u(st({ changelog: "all" }), cl), "/changelog/text");
  const modCl = u(st({ mode: "key", key: "123", changelog: "modified", scope: "all" }), cl);
  is(modCl, "/changelog/text?change=modified");
  const f1 = { channel: "BETA" as const, locale: "EN" as const, secondary_locale: "CHS" as const };
  const f2 = {
    q: "Frostmoon",
    operator: "or" as const,
    scope: "all" as const,
    last_seen_min: "1.4",
    last_seen_max: "4.6",
  };
  const f3 = { sort: "oldest" as const, text_sources: ["TextMap", "Readable"] as su.TextSource[] };
  const f4 = { ref_kinds: ["dialogue", "excel"] as su.RefKind[], speaker_name: "Paimon" };
  const full = u(
    st({ ...f1, ...f2, ...f3, ...f4, excel_filename: "AvatarExcelConfigData", page: 2 }),
  );
  const req =
    "channel=BETA locale=EN secondary=1 q=Frostmoon op=or scope=all ls_min=1.4 ls_max=4.6 refs=dialogue%2Cexcel speaker=Paimon excel=AvatarExcelConfigData page=2";
  has(full, req);
  lacks(full, "history= as_of=");
  const snap = u(
    st({
      scope: "snapshot",
      as_of_version: "2.4",
      last_seen_min: "1.4",
      speaker_name: "Paimon",
      excel_filename: "AvatarExcelConfigData",
      ref_kinds: ["dialogue"],
    }),
  );
  has(snap, "scope=snapshot as_of=2.4");
  lacks(snap, "ls_min= speaker= excel= refs=");
  const rem = u(
    st({
      scope: "removed",
      as_of_version: "2.4",
      last_seen_min: "0.9",
      last_seen_max: "4.6",
      speaker_name: "Paimon",
      ref_kinds: ["excel"],
    }),
  );
  has(rem, "scope=removed ls_min=0.9 ls_max=4.6");
  lacks(rem, "as_of= speaker= refs=");
  const latestWithLs = u(st({ scope: "latest", as_of_version: "2.4", last_seen_min: "1.4" }));
  is(latestWithLs, "/text");
  const keySnap = u(st({ mode: "key", key: "100", scope: "snapshot", as_of_version: "0.9" }));
  has(keySnap, "mode=key key=100 scope=snapshot as_of=0.9");
  const d0 = { channel: "BETA" as const, ref_kinds: ["dialogue", "excel"] as su.RefKind[] };
  const d1 = st({ ...d0, speaker_name: "Paimon", collection_id: "quest:306" });
  const deg = u(d1, { hasChannelDialogue: false });
  has(deg, "channel=BETA refs=excel");
  lacks(deg, "speaker= collection= dialogue");
});

it("checks per-channel dialogue availability and switches text search channel safely", () => {
  const dual = { has_rel_dialogue: true, has_beta_dialogue: true };
  const relOnly = { has_rel_dialogue: true, has_beta_dialogue: false };
  const betaOnly = { has_rel_dialogue: false, has_beta_dialogue: true };
  const versions = mkVersions("7.2 7.3 7.3.50");
  const h = su.channelHasDialogue;
  same([h(dual, "REL"), h(dual, "BETA"), h(relOnly, "BETA")], [true, true, false]);
  is(h(betaOnly, "REL"), false);
  type S = ReturnType<typeof st>;
  const sw = (s: S, ch: "REL" | "BETA", bundle: typeof dual) =>
    su.switchTextSearchChannel(s, ch, { versions, bundle });
  const r0 = { channel: "REL" as const, speaker_name: "Paimon", collection_id: "quest:306" };
  const relSt = st({ ...r0, ref_kinds: ["dialogue"], page: 3 });
  const rD = sw(relSt, "BETA", dual);
  same([rD.channel, rD.page, rD.speaker_name], ["BETA", 1, "Paimon"]);
  same([rD.collection_id, rD.ref_kinds], ["quest:306", ["dialogue"]]);
  const rR = sw(relSt, "BETA", relOnly);
  same([rR.channel, rR.speaker_name, rR.collection_id, rR.ref_kinds], ["BETA", null, null, []]);
  const b0 = {
    channel: "BETA" as const,
    scope: "all" as const,
    first_seen_min: "7.3.50",
    first_seen_max: "7.3",
    last_seen_min: "7.2",
    last_seen_max: "7.3.50",
  };
  const betaSt = st({ ...b0, speaker_name: "Columbina", ref_kinds: ["dialogue"], page: 4 });
  const bD = sw(betaSt, "REL", dual);
  same([bD.channel, bD.page, bD.first_seen_min, bD.first_seen_max], ["REL", 1, null, "7.3"]);
  same([bD.last_seen_min, bD.last_seen_max], ["7.2", null]);
  same([bD.speaker_name, bD.ref_kinds], ["Columbina", ["dialogue"]]);
  const bB = sw(betaSt, "REL", betaOnly);
  same([bB.first_seen_min, bB.speaker_name, bB.ref_kinds], [null, null, []]);
  const snapBetaOnly = sw(
    st({ channel: "BETA", scope: "snapshot", as_of_version: "7.3.50" }),
    "REL",
    dual,
  );
  same([snapBetaOnly.scope, snapBetaOnly.as_of_version], ["latest", null]);
  const snapRel = sw(st({ channel: "BETA", scope: "snapshot", as_of_version: "7.3" }), "REL", dual);
  same([snapRel.scope, snapRel.as_of_version], ["snapshot", "7.3"]);
});

const NAV_SPEC =
  "/text|BETA|||/text?channel=BETA;/changelog/text|BETA|||/changelog/text?channel=BETA;/dialogue|BETA|||/dialogue?channel=BETA;/changelog/dialogue|BETA|||/changelog/dialogue?channel=BETA;/dialogue|BETA||0|/dialogue;/changelog/dialogue|BETA||0|/changelog/dialogue;/text|REL|||/text;/text|REL|EN||/text?locale=EN;/excel|BETA|EN||/excel?channel=BETA&locale=EN;/changelog/excel|BETA|EN||/changelog/excel?channel=BETA&locale=EN;/changelog|BETA|EN||/changelog?channel=BETA&locale=EN;/text|REL|CHS||/text;/|REL|EN||/";
it.each(rows(NAV_SPEC))("nav URL %s", (row) => {
  const [p = "", ch, l, allow, exp] = row.split("|");
  const loc = (l || undefined) as su.Locale | undefined;
  const o = allow ? { allowBetaDialogue: false } : undefined;
  is(su.buildChannelNavUrl(p, ch as "REL" | "BETA", loc, o), exp);
});

it("counts active advanced filters and builds versioned helper URLs", () => {
  const s = st({ text_sources: ["Readable"], first_seen_min: "5.0", speaker_name: "Columbina" });
  is(su.countActiveAdvancedFilters(s), 3);
  is(su.countActiveAdvancedFilters(su.withClearedDialogueFilters(s)), 2);
  is(
    su.countActiveAdvancedFilters(
      st({ scope: "all", last_seen_min: "1.4", first_seen_max: "4.0" }),
    ),
    2,
  );
  is(
    su.countActiveAdvancedFilters(
      st({ scope: "removed", last_seen_max: "4.6", speaker_name: "Paimon", ref_kinds: ["excel"] }),
    ),
    1,
  );
  is(su.countActiveAdvancedFilters(st({ scope: "latest", last_seen_max: "4.6" })), 0);
  const hU = su.buildHelperUrl(
    "/_internal/autocomplete/speakers",
    { q: "Paimon", limit: 10 },
    "dbca4e71",
  );
  is(hU, "/_internal/autocomplete/speakers?q=Paimon&limit=10&v=dbca4e71");
  const h0 = { doc_id: 99, locale: "CHS" as const, text_source: "TextMap" as const };
  const h1 = {
    text: "hello",
    rubies: [],
    score: 1,
    value_first_seen: "7.2",
    value_last_seen: "7.2",
    value_span_ranges: [{ start_seq: 1, end_seq: 1 }],
    keys: [],
  };
  const h2 = { in_latest_rel: true, in_latest_beta: true, total_key_count: 12 };
  const hit: SearchHit = { ...h0, ...h1, ...h2, change: { kind: "modified", old_doc_id: 77 } };
  const cSt = st({ changelog: "all", scope: "all", secondary_locale: "EN" });
  const docUrl = su.buildDocKeysHelperUrl(hit, cSt, "dbca4e71", 5);
  const reqP =
    "doc_id=99 change=all change_kind=modified old_doc_id=77 limit=100 offset=5 v=dbca4e71";
  has(docUrl, reqP);
  lacks(docUrl, "secondary= scope= as_of=");
  const bSt = st({ channel: "BETA", speaker_name: "Paimon", ref_kinds: ["dialogue"] });
  const withD = su.buildDocKeysHelperUrl(hit, bSt, "dbca4e71", 0, 50, true);
  has(withD, "channel=BETA speaker=Paimon refs=dialogue");
  const noD = su.buildDocKeysHelperUrl(hit, bSt, "dbca4e71", 0, 50, false);
  has(noD, "channel=BETA");
  lacks(noD, "speaker= refs=");
  const snapDoc = su.buildDocKeysHelperUrl(
    hit,
    st({ scope: "snapshot", as_of_version: "2.4", speaker_name: "Paimon", last_seen_min: "1.4" }),
    "dbca4e71",
    0,
  );
  has(snapDoc, "scope=snapshot as_of=2.4");
  lacks(snapDoc, "speaker= ls_min=");
  const remDoc = su.buildDocKeysHelperUrl(
    hit,
    st({ scope: "removed", last_seen_max: "4.6", excel_filename: "AvatarExcelConfigData" }),
    "dbca4e71",
    0,
  );
  has(remDoc, "scope=removed ls_max=4.6");
  lacks(remDoc, "excel= as_of=");
});
