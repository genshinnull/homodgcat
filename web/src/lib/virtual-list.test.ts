import { describe, expect, it } from "vitest";

import { DEFAULT_MAX_PHYSICAL_HEIGHT, VirtualHeightModel } from "@/lib/virtual-list.ts";

describe("virtual-list", () => {
  it("tracks exact offsets and variable measured heights without scaling", () => {
    const model = new VirtualHeightModel(1_000, 20);
    expect(model.totalLogicalHeight).toBe(20_000);
    expect(model.physicalHeight).toBe(20_000);
    expect(model.isScaled).toBe(false);
    expect(model.getRowOffset(10)).toBe(200);
    expect(model.findIndexAtOffset(205)).toBe(10);

    model.setEstimatedHeight(5, 80);
    expect(model.totalLogicalHeight).toBe(20_060);
    expect(model.getRowOffset(6)).toBe(180);

    const delta = model.setMeasuredHeight(5, 110);
    expect(delta).toBe(30);
    expect(model.totalLogicalHeight).toBe(20_090);
    expect(model.getRowOffset(6)).toBe(210);
    expect(model.findIndexAtOffset(209)).toBe(5);
    expect(model.findIndexAtOffset(210)).toBe(6);

    const range = model.computeViewportRange(210, 400, 5);
    expect(range.visibleStart).toBe(6);
    expect(range.startIndex).toBe(1);
    expect(range.firstRowPhysicalTop).toBe(20);
  });

  it("caps physical height and maps logical/physical scroll accurately for 650k rows", () => {
    const model = new VirtualHeightModel(650_000, 20);
    expect(model.totalLogicalHeight).toBe(13_000_000);
    expect(model.isScaled).toBe(true);
    expect(model.physicalHeight).toBe(DEFAULT_MAX_PHYSICAL_HEIGHT);

    const viewportHeight = 600;
    const topRange = model.computeViewportRange(0, viewportHeight, 10);
    expect(topRange.visibleStart).toBe(0);
    expect(topRange.firstRowPhysicalTop).toBe(0);

    const targetRow = 618_141;
    const scrollForTarget = model.computeScrollTopForRow(targetRow, viewportHeight, "center");
    const targetRange = model.computeViewportRange(scrollForTarget, viewportHeight, 10);
    expect(targetRange.visibleStart).toBeLessThanOrEqual(targetRow);
    expect(targetRange.visibleEnd).toBeGreaterThanOrEqual(targetRow);

    const rowScreenY =
      targetRange.firstRowPhysicalTop +
      (model.getRowOffset(targetRow) - model.getRowOffset(targetRange.startIndex)) -
      scrollForTarget;
    expect(rowScreenY).toBeGreaterThanOrEqual(250);
    expect(rowScreenY).toBeLessThanOrEqual(350);

    const maxPhysScroll = model.physicalHeight - viewportHeight;
    const bottomRange = model.computeViewportRange(maxPhysScroll, viewportHeight, 10);
    expect(bottomRange.visibleEnd).toBe(649_999);
    const lastRowBottomPhys =
      bottomRange.firstRowPhysicalTop +
      (model.totalLogicalHeight - model.getRowOffset(bottomRange.startIndex));
    expect(Math.abs(lastRowBottomPhys - model.physicalHeight)).toBeLessThanOrEqual(2);
  });

  it("avoids block-sum drift when snapping estimates back to default and on fractional heights", () => {
    const model = new VirtualHeightModel(600, 20);
    for (let i = 0; i < 256; i += 1) {
      model.setEstimatedHeight(i, 35);
      model.setEstimatedHeight(i, 20.1);
    }
    let exactSum = 0;
    for (let i = 0; i < model.count; i += 1) {
      exactSum += model.getRowHeight(i);
    }
    expect(model.totalLogicalHeight).toBe(exactSum);

    const fractional = new VirtualHeightModel(1_000, 20);
    for (let i = 0; i < 256; i += 1) {
      fractional.setMeasuredHeight(i, 20.3);
      fractional.setMeasuredHeight(i, 20.7);
      fractional.setMeasuredHeight(i, 20.1);
    }
    const blockEndOffset = fractional.getRowOffset(256);
    expect(fractional.findIndexAtOffset(blockEndOffset)).toBe(256);
    expect(fractional.findIndexAtOffset(blockEndOffset - 1e-9)).toBeLessThanOrEqual(256);
  });
});
