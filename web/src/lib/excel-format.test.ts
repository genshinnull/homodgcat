import { it } from "vitest";

import * as ef from "@/lib/excel-format.ts";
import { is, ok, rows, same } from "@/test-helpers.ts";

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

it("formats byte sizes and orders version sort keys", () => {
  const sizes = [0, 512, 4_300, 254_000, 14_890_000].map(ef.formatByteSize);
  same(sizes, ["0 B", "512 B", "4.2 KB", "248 KB", "14.2 MB"]);
  const k = ["1.0", "5.8", "7.2", "7.2.54"].map(ef.versionSortKey);
  ok(k[0]! < k[1]! && k[1]! < k[2]! && k[2]! < k[3]!);
  is(ef.versionSortKey(null), -1);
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
