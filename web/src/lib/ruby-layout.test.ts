import { expect, it } from "vitest";

import { RUBY_HORIZONTAL_GAP as GAP, solveSinglePlaneIntervals as solve } from "@/lib/ruby-layout";
import { is, ok, same } from "@/test-helpers.ts";

const iv = (...ps: ReadonlyArray<readonly [number, number]>) =>
  ps.map(([anchorX, width]) => ({ anchorX, width }));

it.each([
  [18, 120, { left: 0, right: 120, dx: 42, checkSide: "right" }],
  [390, 100, { left: 300, right: 400, dx: -40, checkSide: "left" }],
])("clamps single ruby (%i, %i)", (x, w, exp) => same(solve(iv([x, w]), 0, 400)[0], exp));

it("nudges collisions, packs tight containers, shrinks gaps, and distributes overflow", () => {
  const col = solve(iv([100, 42], [128, 42]), 0, 400);
  is(col.length, 2);
  expect(col[1]!.left - col[0]!.right).toBeGreaterThanOrEqual(GAP - 0.01);
  ok(col[0]!.dx < 0 && col[1]!.dx > 0 && Math.abs(col[0]!.dx + col[1]!.dx) <= 0.2);
  const pk = solve(iv([25, 52], [75, 56], [270, 80]), 0, 280);
  ok(pk[0]!.left >= 0 && pk[1]!.left - pk[0]!.right >= GAP - 0.01 && pk[2]!.right <= 280);
  is(pk[2]!.checkSide, "left");
  const cl = (a: number, b: number) => expect(a).toBeCloseTo(b, 4);
  const t = solve(iv([16, 32], [50, 32], [84, 32]), 0, 100, 8);
  cl(t[0]!.left, 0);
  cl(t[1]!.left - t[0]!.right, 2);
  cl(t[2]!.left - t[1]!.right, 2);
  cl(t[2]!.right, 100);
  is(t[2]!.checkSide, "left");
  const ov = solve(iv([20, 45], [50, 45], [80, 45]), 0, 100, 8);
  cl(ov[0]!.left, 0);
  cl(ov[1]!.left, 27.5);
  cl(ov[2]!.right, 100);
});
