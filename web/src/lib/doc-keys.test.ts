import { describe, expect, it } from "vitest";

import { computeDocKeysWindow } from "@/lib/doc-keys";

describe("doc-keys window calculations", () => {
  it("loads all remaining keys in one initial step when total fits under 50", () => {
    const initial = computeDocKeysWindow(5, 5, 18, 500);
    expect(initial).toEqual({
      browsableTotal: 18,
      browsableRemaining: 13,
      nextBatchSize: 13,
      isTruncatedByCap: false,
      isCapReached: false,
    });

    const afterLoad = computeDocKeysWindow(18, 5, 18, 500);
    expect(afterLoad).toEqual({
      browsableTotal: 18,
      browsableRemaining: 0,
      nextBatchSize: 0,
      isTruncatedByCap: false,
      isCapReached: false,
    });
  });

  it("aligns the initial batch to 50 and loads exact remainder on medium hits", () => {
    const initial = computeDocKeysWindow(5, 5, 73, 500);
    expect(initial).toEqual({
      browsableTotal: 73,
      browsableRemaining: 68,
      nextBatchSize: 45,
      isTruncatedByCap: false,
      isCapReached: false,
    });

    const afterInitial = computeDocKeysWindow(50, 5, 73, 500);
    expect(afterInitial).toEqual({
      browsableTotal: 73,
      browsableRemaining: 23,
      nextBatchSize: 23,
      isTruncatedByCap: false,
      isCapReached: false,
    });
  });

  it("caps huge hits at maxDocKeysOffset and flags upfront and cap-reached states", () => {
    const initial = computeDocKeysWindow(5, 5, 7277, 500);
    expect(initial).toEqual({
      browsableTotal: 500,
      browsableRemaining: 495,
      nextBatchSize: 45,
      isTruncatedByCap: true,
      isCapReached: false,
    });

    const mid = computeDocKeysWindow(450, 5, 7277, 500);
    expect(mid).toEqual({
      browsableTotal: 500,
      browsableRemaining: 50,
      nextBatchSize: 50,
      isTruncatedByCap: true,
      isCapReached: false,
    });

    const atCap = computeDocKeysWindow(500, 5, 7277, 500);
    expect(atCap).toEqual({
      browsableTotal: 500,
      browsableRemaining: 0,
      nextBatchSize: 0,
      isTruncatedByCap: true,
      isCapReached: true,
    });
  });

  it("clamps the final batch for non-multiple caps and handles tiny or null caps", () => {
    const customFinal = computeDocKeysWindow(200, 5, 1000, 225);
    expect(customFinal).toEqual({
      browsableTotal: 225,
      browsableRemaining: 25,
      nextBatchSize: 25,
      isTruncatedByCap: true,
      isCapReached: false,
    });

    const tinyCap = computeDocKeysWindow(5, 5, 20, 3);
    expect(tinyCap).toEqual({
      browsableTotal: 5,
      browsableRemaining: 0,
      nextBatchSize: 0,
      isTruncatedByCap: true,
      isCapReached: true,
    });

    const unbounded = computeDocKeysWindow(500, 5, 7277, null);
    expect(unbounded).toEqual({
      browsableTotal: 7277,
      browsableRemaining: 6777,
      nextBatchSize: 50,
      isTruncatedByCap: false,
      isCapReached: false,
    });
  });
});
