import { describe, expect, it } from "vitest";

import { RUBY_HORIZONTAL_GAP, solveSinglePlaneIntervals } from "@/lib/ruby-layout";

describe("ruby-layout", () => {
  it("clamps single rubies cleanly inside left and right container edges", () => {
    const leftClamped = solveSinglePlaneIntervals([{ anchorX: 18, width: 120 }], 0, 400);
    expect(leftClamped[0]).toEqual({
      left: 0,
      right: 120,
      dx: 42,
      checkSide: "right",
    });

    const rightClamped = solveSinglePlaneIntervals([{ anchorX: 390, width: 100 }], 0, 400);
    expect(rightClamped[0]).toEqual({
      left: 300,
      right: 400,
      dx: -40,
      checkSide: "left",
    });
  });

  it("nudges colliding adjacent rubies symmetrically on a single plane without overlapping", () => {
    const solved = solveSinglePlaneIntervals(
      [
        { anchorX: 100, width: 42 },
        { anchorX: 128, width: 42 },
      ],
      0,
      400,
    );
    expect(solved).toHaveLength(2);
    expect(solved[1]!.left - solved[0]!.right).toBeGreaterThanOrEqual(RUBY_HORIZONTAL_GAP - 0.01);
    expect(solved[0]!.dx).toBeLessThan(0);
    expect(solved[1]!.dx).toBeGreaterThan(0);
    expect(Math.abs(solved[0]!.dx + solved[1]!.dx)).toBeLessThanOrEqual(0.2);
  });

  it("packs multiple intervals within tight container bounds without right-edge overflow", () => {
    const solved = solveSinglePlaneIntervals(
      [
        { anchorX: 25, width: 52 },
        { anchorX: 75, width: 56 },
        { anchorX: 270, width: 80 },
      ],
      0,
      280,
    );
    expect(solved[0]!.left).toBeGreaterThanOrEqual(0);
    expect(solved[1]!.left - solved[0]!.right).toBeGreaterThanOrEqual(RUBY_HORIZONTAL_GAP - 0.01);
    expect(solved[2]!.right).toBeLessThanOrEqual(280);
    expect(solved[2]!.checkSide).toBe("left");
  });

  it("shrinks gap cleanly when total width fits with smaller gaps and flips checkSide on tight right edge", () => {
    const tightFit = solveSinglePlaneIntervals(
      [
        { anchorX: 16, width: 32 },
        { anchorX: 50, width: 32 },
        { anchorX: 84, width: 32 },
      ],
      0,
      100,
      8,
    );
    expect(tightFit[0]!.left).toBeCloseTo(0, 4);
    expect(tightFit[1]!.left - tightFit[0]!.right).toBeCloseTo(2, 4);
    expect(tightFit[2]!.left - tightFit[1]!.right).toBeCloseTo(2, 4);
    expect(tightFit[2]!.right).toBeCloseTo(100, 4);
    expect(tightFit[2]!.checkSide).toBe("left");
  });

  it("distributes overflow evenly instead of piling intervals on the right edge", () => {
    const overflow = solveSinglePlaneIntervals(
      [
        { anchorX: 20, width: 45 },
        { anchorX: 50, width: 45 },
        { anchorX: 80, width: 45 },
      ],
      0,
      100,
      8,
    );
    expect(overflow[0]!.left).toBeCloseTo(0, 4);
    expect(overflow[1]!.left).toBeCloseTo(27.5, 4);
    expect(overflow[2]!.right).toBeCloseTo(100, 4);
  });
});
