import { it } from "vitest";

import * as ef from "@/lib/excel-format.ts";
import { is, no, ok, rows, same } from "@/test-helpers.ts";

const SPLITS =
  "MaterialExcelConfigData|Material|ExcelConfigData;ManualTextMapConfigData|ManualTextMap|ConfigData;HyperLinkNameExcelConifgData|HyperLinkName|ExcelConifgData;CustomData|Custom|Data;Data|Data|";
it.each(rows(SPLITS))("splits %s", (row) => {
  const [name = "", a = "", b = ""] = row.split("|");
  same(ef.splitExcelFilename(name), [a, b]);
});

const MATCHES =
  "ReliquaryExcelConfigData||1;ReliquaryExcelConfigData|reliquary|1;MaterialSourceDataExcelConfigData|material source|1;MaterialExcelConfigData|reliquary|0;ReliquaryExcelConfigData|圣遗物|0";
it.each(rows(MATCHES))("matches %s", (row) => {
  const [n = "", q = "", f] = row.split("|");
  is(ef.matchesExcelFilenameQuery(n, q), f === "1");
});

it("formats byte sizes and detects non-trivial version spans", () => {
  const sizes = [0, 512, 4_300, 254_000, 14_890_000].map(ef.formatByteSize);
  same(sizes, ["0 B", "512 B", "4.2 KB", "248 KB", "14.2 MB"]);
  no(ef.hasNonTrivialVersionSpans("1.4", "1.4-7.3", [{ start_seq: 1, end_seq: 53 }], "7.3"));
  no(ef.hasNonTrivialVersionSpans("7.3", "7.3", [{ start_seq: 53, end_seq: 53 }], "7.3"));
  no(ef.hasNonTrivialVersionSpans("1.4", "", [], "7.3"));
  ok(
    ef.hasNonTrivialVersionSpans(
      "1.4",
      "1.4-2.8, 4.0-7.3",
      [
        { start_seq: 1, end_seq: 14 },
        { start_seq: 24, end_seq: 53 },
      ],
      "7.3",
    ),
  );
  ok(ef.hasNonTrivialVersionSpans("1.4", "1.4-5.0", [{ start_seq: 1, end_seq: 35 }], "7.3"));
});

it("splits CamelCase filenames and slash/underscore paths for wbr wrapping", () => {
  same(ef.splitCamelCaseSegments(""), []);
  same(ef.splitCamelCaseSegments("GCGCharExcelConfigData"), [
    "GCG",
    "Char",
    "Excel",
    "Config",
    "Data",
  ]);
  same(ef.splitCamelCaseSegments("WeaponPromote1ExcelConfigData"), [
    "Weapon",
    "Promote1",
    "Excel",
    "Config",
    "Data",
  ]);
  const longName = "ActivityRankedMatchSnowBallLevelDifficultDataExcelConfigData";
  is(ef.splitCamelCaseSegments(longName).join(""), longName);
  same(ef.splitPathSegments(""), []);
  same(ef.splitPathSegments("VO_AQ/VO_NPC/vo_ayaka_mimitomo_hello_01"), [
    "VO_",
    "AQ/",
    "VO_",
    "NPC/",
    "vo_",
    "ayaka_",
    "mimitomo_",
    "hello_",
    "01",
  ]);
  const voicePath = "VO_Freetalk/VO_Lisa/vo_dialog_MDAQ025_lisa_01";
  is(ef.splitPathSegments(voicePath).join(""), voicePath);
});
