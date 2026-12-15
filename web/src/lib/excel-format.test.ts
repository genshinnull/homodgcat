import { describe, expect, it } from "vitest";

import {
  formatByteSize,
  matchesExcelFilenameQuery,
  splitExcelFilename,
  versionSortKey,
} from "@/lib/excel-format.ts";

describe("excel-format", () => {
  it("splits standard Excel suffixes cleanly", () => {
    expect(splitExcelFilename("MaterialExcelConfigData")).toEqual(["Material", "ExcelConfigData"]);
    expect(splitExcelFilename("ManualTextMapConfigData")).toEqual(["ManualTextMap", "ConfigData"]);
    expect(splitExcelFilename("HyperLinkNameExcelConifgData")).toEqual([
      "HyperLinkName",
      "ExcelConifgData",
    ]);
    expect(splitExcelFilename("CustomData")).toEqual(["Custom", "Data"]);
    expect(splitExcelFilename("Data")).toEqual(["Data", ""]);
  });

  it("matches directory queries against filename tokens", () => {
    expect(matchesExcelFilenameQuery("ReliquaryExcelConfigData", "")).toBe(true);
    expect(matchesExcelFilenameQuery("ReliquaryExcelConfigData", "reliquary")).toBe(true);
    expect(matchesExcelFilenameQuery("MaterialSourceDataExcelConfigData", "material source")).toBe(
      true,
    );
    expect(matchesExcelFilenameQuery("MaterialExcelConfigData", "reliquary")).toBe(false);
    expect(matchesExcelFilenameQuery("ReliquaryExcelConfigData", "圣遗物")).toBe(false);
  });

  it("formats byte sizes and version sort keys readably", () => {
    expect(formatByteSize(0)).toBe("0 B");
    expect(formatByteSize(512)).toBe("512 B");
    expect(formatByteSize(4_300)).toBe("4.2 KB");
    expect(formatByteSize(254_000)).toBe("248 KB");
    expect(formatByteSize(14_890_000)).toBe("14.2 MB");
    expect(versionSortKey("1.0")).toBeLessThan(versionSortKey("5.8"));
    expect(versionSortKey("5.8")).toBeLessThan(versionSortKey("7.2"));
    expect(versionSortKey("7.2")).toBeLessThan(versionSortKey("7.2.54"));
    expect(versionSortKey(null)).toBe(-1);
  });
});
