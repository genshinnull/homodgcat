export const DEFAULT_MAX_PHYSICAL_HEIGHT = 8_000_000;

const BLOCK_SHIFT = 8;
const BLOCK_SIZE = 1 << BLOCK_SHIFT;

export interface VirtualViewportRange {
  readonly physicalHeight: number;
  readonly totalLogicalHeight: number;
  readonly isScaled: boolean;
  readonly logicalScrollTop: number;
  readonly visibleStart: number;
  readonly visibleEnd: number;
  readonly startIndex: number;
  readonly endIndex: number;
  readonly firstRowPhysicalTop: number;
}

export class RowMeasureBatch {
  private model: VirtualHeightModel | null = null;
  private readonly deltas = new Map<number, number>();

  record(activeModel: VirtualHeightModel, rowIdx: number, height: number): void {
    if (this.model !== activeModel) {
      this.deltas.clear();
      this.model = activeModel;
    }
    this.deltas.set(rowIdx, height);
  }

  flush(
    activeModel: VirtualHeightModel,
    visibleStart: number,
  ): { readonly changed: boolean; readonly anchorDelta: number } {
    if (this.deltas.size === 0 || this.model !== activeModel) {
      this.deltas.clear();
      this.model = null;
      return { changed: false, anchorDelta: 0 };
    }
    let anchorDelta = 0;
    let changed = false;
    for (const [rowIdx, measuredHeight] of this.deltas) {
      const delta = activeModel.setMeasuredHeight(rowIdx, measuredHeight);
      if (delta !== 0) {
        changed = true;
        if (rowIdx < visibleStart) {
          anchorDelta += delta;
        }
      }
    }
    this.deltas.clear();
    this.model = null;
    return { changed, anchorDelta };
  }

  clear(): void {
    this.deltas.clear();
    this.model = null;
  }
}

export class VirtualHeightModel {
  readonly count: number;
  readonly defaultHeight: number;
  readonly maxPhysicalHeight: number;
  private readonly blockTotals: Float64Array;
  private readonly estimatedHeights = new Map<number, number>();
  private readonly measuredHeights = new Map<number, number>();
  private totalLogicalHeightValue: number;

  constructor(
    count: number,
    defaultHeight: number,
    maxPhysicalHeight: number = DEFAULT_MAX_PHYSICAL_HEIGHT,
  ) {
    this.count = Math.max(0, count);
    this.defaultHeight = Math.max(1, defaultHeight);
    this.maxPhysicalHeight = Math.max(1, maxPhysicalHeight);
    const numBlocks = this.count === 0 ? 0 : ((this.count - 1) >> BLOCK_SHIFT) + 1;
    this.blockTotals = new Float64Array(numBlocks);
    for (let b = 0; b < numBlocks; b += 1) {
      const start = b << BLOCK_SHIFT;
      const len = Math.min(BLOCK_SIZE, this.count - start);
      this.blockTotals[b] = len * this.defaultHeight;
    }
    this.totalLogicalHeightValue = this.count * this.defaultHeight;
  }

  get totalLogicalHeight(): number {
    return this.totalLogicalHeightValue;
  }

  get physicalHeight(): number {
    return Math.min(this.totalLogicalHeightValue, this.maxPhysicalHeight);
  }

  get isScaled(): boolean {
    return this.totalLogicalHeightValue > this.maxPhysicalHeight;
  }

  getRowHeight(index: number): number {
    if (index < 0 || index >= this.count) {
      return 0;
    }
    return (
      this.measuredHeights.get(index) ?? this.estimatedHeights.get(index) ?? this.defaultHeight
    );
  }

  setEstimatedHeight(index: number, height: number): void {
    if (index < 0 || index >= this.count) {
      return;
    }
    const clamped = Math.max(1, height);
    const snapToDefault = Math.abs(clamped - this.defaultHeight) < 0.25;
    const target = snapToDefault ? this.defaultHeight : clamped;
    if (this.measuredHeights.has(index)) {
      if (snapToDefault) {
        this.estimatedHeights.delete(index);
      } else {
        this.estimatedHeights.set(index, target);
      }
      return;
    }
    const prev = this.estimatedHeights.get(index) ?? this.defaultHeight;
    if (Math.abs(target - prev) < 0.25) {
      return;
    }
    if (snapToDefault) {
      this.estimatedHeights.delete(index);
    } else {
      this.estimatedHeights.set(index, target);
    }
    const delta = target - prev;
    const blockIdx = index >> BLOCK_SHIFT;
    this.blockTotals[blockIdx] = (this.blockTotals[blockIdx] ?? 0) + delta;
    this.totalLogicalHeightValue += delta;
  }

  setMeasuredHeight(index: number, height: number): number {
    if (index < 0 || index >= this.count) {
      return 0;
    }
    const clamped = Math.max(1, height);
    const prev = this.getRowHeight(index);
    const delta = clamped - prev;
    if (Math.abs(delta) < 0.25) {
      if (!this.measuredHeights.has(index)) {
        this.measuredHeights.set(index, prev);
      }
      return 0;
    }
    this.measuredHeights.set(index, clamped);
    const blockIdx = index >> BLOCK_SHIFT;
    this.blockTotals[blockIdx] = (this.blockTotals[blockIdx] ?? 0) + delta;
    this.totalLogicalHeightValue += delta;
    return delta;
  }

  clearMeasurements(): void {
    if (this.measuredHeights.size === 0) {
      return;
    }
    for (const [index, measured] of this.measuredHeights) {
      const target = this.estimatedHeights.get(index) ?? this.defaultHeight;
      const delta = target - measured;
      const blockIdx = index >> BLOCK_SHIFT;
      this.blockTotals[blockIdx] = (this.blockTotals[blockIdx] ?? 0) + delta;
      this.totalLogicalHeightValue += delta;
    }
    this.measuredHeights.clear();
  }

  getRowOffset(index: number): number {
    if (index <= 0 || this.count === 0) {
      return 0;
    }
    if (index >= this.count) {
      return this.totalLogicalHeightValue;
    }
    const targetBlock = index >> BLOCK_SHIFT;
    let offset = 0;
    for (let b = 0; b < targetBlock; b += 1) {
      offset += this.blockTotals[b] ?? 0;
    }
    const blockStart = targetBlock << BLOCK_SHIFT;
    for (let i = blockStart; i < index; i += 1) {
      offset += this.getRowHeight(i);
    }
    return offset;
  }

  findIndexAtOffset(logicalOffset: number): number {
    if (this.count === 0) {
      return 0;
    }
    if (logicalOffset <= 0) {
      return 0;
    }
    if (logicalOffset >= this.totalLogicalHeightValue) {
      return this.count - 1;
    }
    let acc = 0;
    let blockIdx = 0;
    const numBlocks = this.blockTotals.length;
    while (blockIdx < numBlocks - 1) {
      const blockH = this.blockTotals[blockIdx] ?? 0;
      if (acc + blockH > logicalOffset) {
        break;
      }
      acc += blockH;
      blockIdx += 1;
    }
    const blockStart = blockIdx << BLOCK_SHIFT;
    const blockEnd = Math.min(this.count, blockStart + BLOCK_SIZE);
    for (let i = blockStart; i < blockEnd; i += 1) {
      const rowH = this.getRowHeight(i);
      if (acc + rowH > logicalOffset) {
        return i;
      }
      acc += rowH;
    }
    return Math.min(this.count - 1, blockEnd);
  }

  physicalToLogicalScroll(physicalScrollTop: number, viewportHeight: number): number {
    const clampedPhys = Math.max(0, physicalScrollTop);
    const physHeight = this.physicalHeight;
    const maxLogical = Math.max(0, this.totalLogicalHeightValue - viewportHeight);
    if (!this.isScaled) {
      return Math.min(clampedPhys, maxLogical);
    }
    const maxPhysical = Math.max(1, physHeight - viewportHeight);
    const ratio = Math.min(1, clampedPhys / maxPhysical);
    return ratio * maxLogical;
  }

  logicalToPhysicalScroll(logicalScrollTop: number, viewportHeight: number): number {
    const clampedLogical = Math.max(0, logicalScrollTop);
    const physHeight = this.physicalHeight;
    const maxLogical = Math.max(0, this.totalLogicalHeightValue - viewportHeight);
    if (maxLogical === 0) {
      return 0;
    }
    if (!this.isScaled) {
      return Math.min(clampedLogical, maxLogical);
    }
    const maxPhysical = Math.max(0, physHeight - viewportHeight);
    const ratio = Math.min(1, clampedLogical / maxLogical);
    return ratio * maxPhysical;
  }

  computeScrollTopForRow(
    index: number,
    viewportHeight: number,
    align: "start" | "center" | "nearest" = "center",
    currentPhysicalScrollTop = 0,
  ): number {
    if (this.count === 0) {
      return 0;
    }
    const clampedIdx = Math.max(0, Math.min(this.count - 1, index));
    const rowTop = this.getRowOffset(clampedIdx);
    const rowHeight = this.getRowHeight(clampedIdx);
    const maxLogical = Math.max(0, this.totalLogicalHeightValue - viewportHeight);
    let targetLogical: number;
    if (align === "start") {
      targetLogical = rowTop;
    } else if (align === "nearest") {
      const curLogical = this.physicalToLogicalScroll(currentPhysicalScrollTop, viewportHeight);
      if (rowTop >= curLogical && rowTop + rowHeight <= curLogical + viewportHeight) {
        return currentPhysicalScrollTop;
      }
      targetLogical = rowTop < curLogical ? rowTop : rowTop + rowHeight - viewportHeight;
    } else {
      targetLogical = rowTop - Math.max(0, (viewportHeight - rowHeight) / 2);
    }
    const clampedLogical = Math.max(0, Math.min(maxLogical, targetLogical));
    return this.logicalToPhysicalScroll(clampedLogical, viewportHeight);
  }

  computeViewportRange(
    physicalScrollTop: number,
    viewportHeight: number,
    overscan: number,
  ): VirtualViewportRange {
    const safeViewport = Math.max(1, viewportHeight);
    const physHeight = this.physicalHeight;
    if (this.count === 0) {
      return {
        physicalHeight: 0,
        totalLogicalHeight: 0,
        isScaled: false,
        logicalScrollTop: 0,
        visibleStart: 0,
        visibleEnd: -1,
        startIndex: 0,
        endIndex: -1,
        firstRowPhysicalTop: 0,
      };
    }
    const maxPhysical = Math.max(0, physHeight - safeViewport);
    const clampedPhysicalTop = Math.max(0, Math.min(physicalScrollTop, maxPhysical));
    const logicalScrollTop = this.physicalToLogicalScroll(clampedPhysicalTop, safeViewport);
    const visibleStart = this.findIndexAtOffset(logicalScrollTop);
    const visibleEnd = this.findIndexAtOffset(logicalScrollTop + safeViewport);
    const startIndex = Math.max(0, visibleStart - overscan);
    const endIndex = Math.min(this.count - 1, visibleEnd + overscan);
    const startLogicalOffset = this.getRowOffset(startIndex);
    const firstRowPhysicalTop = Math.round(
      clampedPhysicalTop + (startLogicalOffset - logicalScrollTop),
    );
    return {
      physicalHeight: Math.ceil(physHeight),
      totalLogicalHeight: this.totalLogicalHeightValue,
      isScaled: this.isScaled,
      logicalScrollTop,
      visibleStart,
      visibleEnd,
      startIndex,
      endIndex,
      firstRowPhysicalTop,
    };
  }
}
