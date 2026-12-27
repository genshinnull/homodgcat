import { afterEach, expect, it, vi } from "vitest";

import {
  RUBY_HORIZONTAL_GAP as GAP,
  layoutContainersBatch,
  solveSinglePlaneIntervals as solve,
} from "@/lib/ruby-layout";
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

afterEach(() => vi.unstubAllGlobals());

it("batches DOM style writes before reads across multiple rubies in a container", () => {
  const ops: string[] = [];
  const mkEl = (
    name: string,
    r: { left: number; right: number; width: number; height: number; bottom: number },
  ) => {
    const props = new Map<string, string>();
    return {
      dataset: {} as Record<string, string>,
      style: {
        setProperty: (k: string, v: string) => {
          ops.push(`W:${name}:${k}`);
          props.set(k, v);
        },
      },
      getBoundingClientRect: () => {
        ops.push(`R:${name}`);
        return r;
      },
      props,
    };
  };
  const mkWrap = (id: string, x: number, y: number) => {
    const floatEl = mkEl(`f${id}`, {
      left: x - 20,
      right: x + 20,
      width: 40,
      height: 12,
      bottom: y - 14,
    });
    const strutEl = mkEl(`s${id}`, { left: x, right: x, width: 0, height: 20, bottom: y });
    const anchor = mkEl(`a${id}`, {
      left: x - 10,
      right: x + 10,
      width: 20,
      height: 14,
      bottom: y,
    });
    const wrap = {
      querySelector: (sel: string) =>
        sel === "[data-ruby-float]"
          ? floatEl
          : sel === "[data-ruby-strut]"
            ? strutEl
            : sel === '[data-ruby-anchor="single"]'
              ? anchor
              : null,
    };
    return { wrap, floatEl, strutEl };
  };
  const w1 = mkWrap("1", 50, 20);
  const w2 = mkWrap("2", 120, 60);
  const container = {
    getBoundingClientRect: () => {
      ops.push("R:c");
      return { left: 0, right: 320, width: 320, height: 100, bottom: 100 };
    },
    querySelectorAll: () => [w1.wrap, w2.wrap],
  } as unknown as HTMLElement;
  vi.stubGlobal("getComputedStyle", () => ({
    paddingLeft: "0px",
    paddingRight: "0px",
    borderLeftWidth: "0px",
    borderRightWidth: "0px",
    fontSize: "14px",
  }));

  layoutContainersBatch([container]);

  const transitions = ops.reduce(
    (acc, op, i) => (i > 0 && ops[i - 1]![0] !== op[0] ? acc + 1 : acc),
    0,
  );
  expect(transitions).toBeLessThanOrEqual(2);
  is(w1.floatEl.props.get("--ruby-dx"), "0px");
  is(w2.floatEl.props.get("--ruby-dx"), "0px");
  ok(Boolean(w1.strutEl.props.get("--ruby-strut-h")));
  ok(Boolean(w2.strutEl.props.get("--ruby-strut-h")));
});
