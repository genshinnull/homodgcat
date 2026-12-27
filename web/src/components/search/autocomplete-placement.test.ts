import { describe, expect, it } from "vitest";

import { computeDropdownPlacement } from "@/components/search/AutocompleteInput.svelte";

describe("computeDropdownPlacement", () => {
  it("opens downward with full height when ample space exists below", () => {
    expect(computeDropdownPlacement(120, 160, 0, 844)).toEqual({
      dropUp: false,
      maxHeight: 240,
    });
  });

  it("flips upward when input is near mobile viewport bottom", () => {
    expect(computeDropdownPlacement(787, 827, 0, 844)).toEqual({
      dropUp: true,
      maxHeight: 240,
    });
  });

  it("clamps max height within reduced visualViewport when software keyboard is open", () => {
    expect(computeDropdownPlacement(200, 240, 0, 420)).toEqual({
      dropUp: true,
      maxHeight: 188,
    });
  });

  it("stays downward and clamps height when tighter above than below", () => {
    expect(computeDropdownPlacement(90, 130, 0, 320)).toEqual({
      dropUp: false,
      maxHeight: 178,
    });
  });

  it("accounts for non-zero visualViewport offsetTop", () => {
    expect(computeDropdownPlacement(350, 390, 200, 560)).toEqual({
      dropUp: false,
      maxHeight: 158,
    });
    expect(computeDropdownPlacement(460, 500, 200, 560)).toEqual({
      dropUp: true,
      maxHeight: 240,
    });
  });
});
