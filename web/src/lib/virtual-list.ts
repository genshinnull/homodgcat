export const DEFAULT_MAX_PHYSICAL_HEIGHT = 8_000_000;

const BLOCK_SHIFT = 8;
const BLOCK_SIZE = 1 << BLOCK_SHIFT;
const clamp = (v: number, lo: number, hi: number): number => Math.max(lo, Math.min(hi, v));

export class RowMeasureBatch {
  #model: VirtualHeightModel | null = null;
  readonly #deltas = new Map<number, number>();

  record(activeModel: VirtualHeightModel, rowIdx: number, height: number): void {
    if (this.#model !== activeModel) {
      this.#deltas.clear();
      this.#model = activeModel;
    }
    this.#deltas.set(rowIdx, height);
  }

  flush(activeModel: VirtualHeightModel, visibleStart: number) {
    let anchorDelta = 0;
    let changed = false;
    if (this.#deltas.size > 0 && this.#model === activeModel) {
      for (const [rowIdx, h] of this.#deltas) {
        const delta = activeModel.setMeasuredHeight(rowIdx, h);
        if (delta !== 0) {
          changed = true;
          if (rowIdx < visibleStart) anchorDelta += delta;
        }
      }
    }
    this.clear();
    return { changed, anchorDelta };
  }

  clear(): void {
    this.#deltas.clear();
    this.#model = null;
  }
}

export class VirtualHeightModel {
  readonly count: number;
  readonly defaultHeight: number;
  readonly maxPhysicalHeight: number;
  readonly #blockTotals: Float64Array;
  readonly #estimated = new Map<number, number>();
  readonly #measured = new Map<number, number>();
  #totalLogical: number;

  constructor(
    count: number,
    defaultHeight: number,
    maxPhysicalHeight = DEFAULT_MAX_PHYSICAL_HEIGHT,
  ) {
    this.count = Math.max(0, count);
    this.defaultHeight = Math.max(1, defaultHeight);
    this.maxPhysicalHeight = Math.max(1, maxPhysicalHeight);
    const numBlocks = this.count ? ((this.count - 1) >> BLOCK_SHIFT) + 1 : 0;
    this.#blockTotals = new Float64Array(numBlocks);
    for (let b = 0; b < numBlocks; b += 1) {
      this.#blockTotals[b] =
        Math.min(BLOCK_SIZE, this.count - (b << BLOCK_SHIFT)) * this.defaultHeight;
    }
    this.#totalLogical = this.count * this.defaultHeight;
  }

  get totalLogicalHeight(): number {
    return this.#totalLogical;
  }
  get physicalHeight(): number {
    return Math.min(this.#totalLogical, this.maxPhysicalHeight);
  }
  get isScaled(): boolean {
    return this.#totalLogical > this.maxPhysicalHeight;
  }

  #applyDelta(index: number, delta: number): void {
    const b = index >> BLOCK_SHIFT;
    this.#blockTotals[b] = (this.#blockTotals[b] ?? 0) + delta;
    this.#totalLogical += delta;
  }

  getRowHeight(index: number): number {
    return index < 0 || index >= this.count
      ? 0
      : (this.#measured.get(index) ?? this.#estimated.get(index) ?? this.defaultHeight);
  }

  setEstimatedHeight(index: number, height: number): void {
    if (index < 0 || index >= this.count) return;
    const clamped = Math.max(1, height);
    const snap = Math.abs(clamped - this.defaultHeight) < 0.25;
    const target = snap ? this.defaultHeight : clamped;
    const prev = this.#estimated.get(index) ?? this.defaultHeight;
    if (snap) this.#estimated.delete(index);
    else this.#estimated.set(index, target);
    if (!this.#measured.has(index) && Math.abs(target - prev) >= 0.25) {
      this.#applyDelta(index, target - prev);
    }
  }

  setMeasuredHeight(index: number, height: number): number {
    if (index < 0 || index >= this.count) return 0;
    const clamped = Math.max(1, height);
    const prev = this.getRowHeight(index);
    const delta = clamped - prev;
    if (Math.abs(delta) < 0.25) {
      if (!this.#measured.has(index)) this.#measured.set(index, prev);
      return 0;
    }
    this.#measured.set(index, clamped);
    this.#applyDelta(index, delta);
    return delta;
  }

  clearMeasurements(): void {
    for (const [index, measured] of this.#measured) {
      this.#applyDelta(index, (this.#estimated.get(index) ?? this.defaultHeight) - measured);
    }
    this.#measured.clear();
  }

  getRowOffset(index: number): number {
    if (index <= 0 || !this.count) return 0;
    if (index >= this.count) return this.#totalLogical;
    const targetBlock = index >> BLOCK_SHIFT;
    let offset = 0;
    for (let b = 0; b < targetBlock; b += 1) offset += this.#blockTotals[b] ?? 0;
    for (let i = targetBlock << BLOCK_SHIFT; i < index; i += 1) offset += this.getRowHeight(i);
    return offset;
  }

  findIndexAtOffset(logicalOffset: number): number {
    if (!this.count || logicalOffset <= 0) return 0;
    if (logicalOffset >= this.#totalLogical) return this.count - 1;
    let acc = 0;
    let b = 0;
    while (b < this.#blockTotals.length - 1 && acc + (this.#blockTotals[b] ?? 0) <= logicalOffset) {
      acc += this.#blockTotals[b++] ?? 0;
    }
    const start = b << BLOCK_SHIFT;
    const end = Math.min(this.count, start + BLOCK_SIZE);
    for (let i = start; i < end; i += 1) {
      const h = this.getRowHeight(i);
      if (acc + h > logicalOffset) return i;
      acc += h;
    }
    return Math.min(this.count - 1, end);
  }

  #scaleScroll(pos: number, viewportHeight: number, toPhysical: boolean): number {
    const maxL = Math.max(0, this.#totalLogical - viewportHeight);
    const clamped = Math.max(0, pos);
    if (!this.isScaled) return Math.min(clamped, maxL);
    const maxP = Math.max(0, this.physicalHeight - viewportHeight);
    return toPhysical
      ? maxL === 0
        ? 0
        : Math.min(1, clamped / maxL) * maxP
      : Math.min(1, clamped / Math.max(1, maxP)) * maxL;
  }

  physicalToLogicalScroll(physicalScrollTop: number, viewportHeight: number): number {
    return this.#scaleScroll(physicalScrollTop, viewportHeight, false);
  }

  logicalToPhysicalScroll(logicalScrollTop: number, viewportHeight: number): number {
    return this.#scaleScroll(logicalScrollTop, viewportHeight, true);
  }

  computeScrollTopForRow(
    index: number,
    viewportHeight: number,
    align: "start" | "center" | "nearest" = "center",
    currentPhysicalScrollTop = 0,
  ): number {
    if (!this.count) return 0;
    const idx = clamp(index, 0, this.count - 1);
    const rowTop = this.getRowOffset(idx);
    const rowHeight = this.getRowHeight(idx);
    let targetLogical: number;
    if (align === "start") {
      targetLogical = rowTop;
    } else if (align === "nearest") {
      const cur = this.physicalToLogicalScroll(currentPhysicalScrollTop, viewportHeight);
      if (rowTop >= cur && rowTop + rowHeight <= cur + viewportHeight)
        return currentPhysicalScrollTop;
      targetLogical = rowTop < cur ? rowTop : rowTop + rowHeight - viewportHeight;
    } else {
      targetLogical = rowTop - Math.max(0, (viewportHeight - rowHeight) / 2);
    }
    return this.logicalToPhysicalScroll(
      clamp(targetLogical, 0, Math.max(0, this.#totalLogical - viewportHeight)),
      viewportHeight,
    );
  }

  computeViewportRange(physicalScrollTop: number, viewportHeight: number, overscan: number) {
    const vp = Math.max(1, viewportHeight);
    const phys = this.count ? this.physicalHeight : 0;
    const clampedTop = this.count ? clamp(physicalScrollTop, 0, Math.max(0, phys - vp)) : 0;
    const logicalScrollTop = this.count ? this.physicalToLogicalScroll(clampedTop, vp) : 0;
    const visibleStart = this.count ? this.findIndexAtOffset(logicalScrollTop) : 0;
    const visibleEnd = this.count ? this.findIndexAtOffset(logicalScrollTop + vp) : -1;
    const startIndex = this.count ? Math.max(0, visibleStart - overscan) : 0;
    return {
      physicalHeight: Math.ceil(phys),
      totalLogicalHeight: this.#totalLogical,
      isScaled: this.count ? this.isScaled : false,
      logicalScrollTop,
      visibleStart,
      visibleEnd,
      startIndex,
      endIndex: this.count ? Math.min(this.count - 1, visibleEnd + overscan) : -1,
      firstRowPhysicalTop: this.count
        ? Math.round(clampedTop + (this.getRowOffset(startIndex) - logicalScrollTop))
        : 0,
    };
  }
}
