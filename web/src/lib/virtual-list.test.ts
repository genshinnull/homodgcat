import { expect, it } from "vitest";

import { DEFAULT_MAX_PHYSICAL_HEIGHT as MAX_H, VirtualHeightModel } from "@/lib/virtual-list.ts";
import { is, ok, same } from "@/test-helpers.ts";

it("tracks exact offsets and variable measured heights without scaling", () => {
  const m = new VirtualHeightModel(1_000, 20);
  same([m.totalLogicalHeight, m.physicalHeight, m.isScaled], [20_000, 20_000, false]);
  same([m.getRowOffset(10), m.findIndexAtOffset(205)], [200, 10]);
  m.setEstimatedHeight(5, 80);
  same([m.totalLogicalHeight, m.getRowOffset(6)], [20_060, 180]);
  const d = m.setMeasuredHeight(5, 110);
  same([d, m.totalLogicalHeight, m.getRowOffset(6)], [30, 20_090, 210]);
  same([m.findIndexAtOffset(209), m.findIndexAtOffset(210)], [5, 6]);
  const r = m.computeViewportRange(210, 400, 5);
  same([r.visibleStart, r.startIndex, r.firstRowPhysicalTop], [6, 1, 20]);
});

it("caps physical height and maps logical/physical scroll accurately for 650k rows", () => {
  const m = new VirtualHeightModel(650_000, 20);
  same([m.totalLogicalHeight, m.isScaled, m.physicalHeight], [13_000_000, true, MAX_H]);
  const vh = 600;
  const top = m.computeViewportRange(0, vh, 10);
  same([top.visibleStart, top.firstRowPhysicalTop], [0, 0]);
  const row = 618_141;
  const scroll = m.computeScrollTopForRow(row, vh, "center");
  const t = m.computeViewportRange(scroll, vh, 10);
  ok(t.visibleStart <= row && t.visibleEnd >= row);
  const y = t.firstRowPhysicalTop + (m.getRowOffset(row) - m.getRowOffset(t.startIndex)) - scroll;
  ok(y >= 250 && y <= 350);
  const b = m.computeViewportRange(m.physicalHeight - vh, vh, 10);
  is(b.visibleEnd, 649_999);
  const lastB = b.firstRowPhysicalTop + (m.totalLogicalHeight - m.getRowOffset(b.startIndex));
  expect(Math.abs(lastB - m.physicalHeight)).toBeLessThanOrEqual(2);
});

it("avoids block-sum drift on estimate snaps and fractional heights", () => {
  const m = new VirtualHeightModel(600, 20);
  for (let i = 0; i < 256; i += 1) {
    m.setEstimatedHeight(i, 35);
    m.setEstimatedHeight(i, 20.1);
  }
  let exactSum = 0;
  for (let i = 0; i < m.count; i += 1) exactSum += m.getRowHeight(i);
  is(m.totalLogicalHeight, exactSum);
  const f = new VirtualHeightModel(1_000, 20);
  for (let i = 0; i < 256; i += 1) {
    f.setMeasuredHeight(i, 20.3);
    f.setMeasuredHeight(i, 20.7);
    f.setMeasuredHeight(i, 20.1);
  }
  const end = f.getRowOffset(256);
  is(f.findIndexAtOffset(end), 256);
  expect(f.findIndexAtOffset(end - 1e-9)).toBeLessThanOrEqual(256);
});
