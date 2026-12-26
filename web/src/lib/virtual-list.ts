import { clamp } from "@/lib/utils.ts";

export const DEFAULT_MAX_PHYSICAL_HEIGHT = 8_000_000;
const BLOCK_SHIFT = 8;
const BLOCK_SIZE = 1 << BLOCK_SHIFT;

export class RowMeasureBatch {
  #model: VirtualHeightModel | null = null;
  readonly #deltas = new Map<number, number>();
  record(model: VirtualHeightModel, rowIdx: number, height: number): void {
    if (this.#model !== model) {
      this.#deltas.clear();
      this.#model = model;
    }
    this.#deltas.set(rowIdx, height);
  }
  flush(model: VirtualHeightModel, visibleStart: number) {
    let [anchorDelta, changed] = [0, false];
    if (this.#model === model) {
      for (const [idx, h] of this.#deltas) {
        const d = model.setMeasuredHeight(idx, h);
        if (!d) continue;
        changed = true;
        if (idx < visibleStart) anchorDelta += d;
      }
    }
    this.clear();
    return { changed, anchorDelta };
  }
  clear = () => (this.#deltas.clear(), (this.#model = null));
}

export class VirtualHeightModel {
  readonly count: number;
  readonly defaultHeight: number;
  readonly maxPhysicalHeight: number;
  readonly #blocks: Float64Array;
  readonly #est = new Map<number, number>();
  readonly #meas = new Map<number, number>();
  #totalLogical: number;
  constructor(
    count: number,
    defaultHeight: number,
    maxPhysicalHeight = DEFAULT_MAX_PHYSICAL_HEIGHT,
  ) {
    this.count = Math.max(0, count);
    this.defaultHeight = Math.max(1, defaultHeight);
    this.maxPhysicalHeight = Math.max(1, maxPhysicalHeight);
    const n = this.count ? ((this.count - 1) >> BLOCK_SHIFT) + 1 : 0;
    this.#blocks = Float64Array.from(
      { length: n },
      (_, b) => Math.min(BLOCK_SIZE, this.count - (b << BLOCK_SHIFT)) * this.defaultHeight,
    );
    this.#totalLogical = this.count * this.defaultHeight;
  }
  get totalLogicalHeight() {
    return this.#totalLogical;
  }
  get physicalHeight() {
    return Math.min(this.#totalLogical, this.maxPhysicalHeight);
  }
  get isScaled() {
    return this.#totalLogical > this.maxPhysicalHeight;
  }
  #add(index: number, delta: number): void {
    const b = index >> BLOCK_SHIFT;
    this.#blocks[b] = (this.#blocks[b] ?? 0) + delta;
    this.#totalLogical += delta;
  }
  getRowHeight = (i: number) =>
    i < 0 || i >= this.count ? 0 : (this.#meas.get(i) ?? this.#est.get(i) ?? this.defaultHeight);
  setEstimatedHeight(i: number, height: number): void {
    if (i < 0 || i >= this.count) return;
    const h = Math.max(1, height);
    const snap = Math.abs(h - this.defaultHeight) < 0.25;
    const [target, prev] = [snap ? this.defaultHeight : h, this.#est.get(i) ?? this.defaultHeight];
    if (snap) this.#est.delete(i);
    else this.#est.set(i, target);
    if (!this.#meas.has(i) && Math.abs(target - prev) >= 0.25) this.#add(i, target - prev);
  }
  setMeasuredHeight(i: number, height: number): number {
    if (i < 0 || i >= this.count) return 0;
    const [h, prev] = [Math.max(1, height), this.getRowHeight(i)];
    const delta = h - prev;
    if (Math.abs(delta) < 0.25) {
      if (!this.#meas.has(i)) this.#meas.set(i, prev);
      return 0;
    }
    this.#meas.set(i, h);
    this.#add(i, delta);
    return delta;
  }
  clearMeasurements(): void {
    for (const [i, m] of this.#meas) this.#add(i, (this.#est.get(i) ?? this.defaultHeight) - m);
    this.#meas.clear();
  }
  getRowOffset(index: number): number {
    if (index <= 0 || !this.count) return 0;
    if (index >= this.count) return this.#totalLogical;
    const tb = index >> BLOCK_SHIFT;
    let off = 0;
    for (let b = 0; b < tb; b += 1) off += this.#blocks[b] ?? 0;
    for (let i = tb << BLOCK_SHIFT; i < index; i += 1) off += this.getRowHeight(i);
    return off;
  }
  findIndexAtOffset(logicalOffset: number): number {
    if (!this.count || logicalOffset <= 0) return 0;
    if (logicalOffset >= this.#totalLogical) return this.count - 1;
    let [acc, b] = [0, 0];
    while (b < this.#blocks.length - 1 && acc + (this.#blocks[b] ?? 0) <= logicalOffset)
      acc += this.#blocks[b++] ?? 0;
    const [start, end] = [b << BLOCK_SHIFT, Math.min(this.count, (b << BLOCK_SHIFT) + BLOCK_SIZE)];
    for (let i = start; i < end; i += 1) {
      const h = this.getRowHeight(i);
      if (acc + h > logicalOffset) return i;
      acc += h;
    }
    return Math.min(this.count - 1, end);
  }
  #scale(pos: number, vp: number, toPhys: boolean): number {
    const [maxL, c] = [Math.max(0, this.#totalLogical - vp), Math.max(0, pos)];
    if (!this.isScaled) return Math.min(c, maxL);
    const maxP = Math.max(0, this.physicalHeight - vp);
    return toPhys
      ? maxL === 0
        ? 0
        : Math.min(1, c / maxL) * maxP
      : Math.min(1, c / Math.max(1, maxP)) * maxL;
  }
  physicalToLogicalScroll = (physTop: number, vp: number) => this.#scale(physTop, vp, false);
  logicalToPhysicalScroll = (logTop: number, vp: number) => this.#scale(logTop, vp, true);
  computeScrollTopForRow(
    index: number,
    vp: number,
    align: "start" | "center" | "nearest" = "center",
    curPhys = 0,
  ): number {
    if (!this.count) return 0;
    const idx = clamp(index, 0, this.count - 1);
    const [top, h] = [this.getRowOffset(idx), this.getRowHeight(idx)];
    let target = align === "start" ? top : top - Math.max(0, (vp - h) / 2);
    if (align === "nearest") {
      const cur = this.physicalToLogicalScroll(curPhys, vp);
      if (top >= cur && top + h <= cur + vp) return curPhys;
      target = top < cur ? top : top + h - vp;
    }
    return this.logicalToPhysicalScroll(clamp(target, 0, Math.max(0, this.#totalLogical - vp)), vp);
  }
  computeViewportRange(physTop: number, viewportHeight: number, overscan: number) {
    const [n, vp, phys] = [this.count, Math.max(1, viewportHeight), this.physicalHeight];
    const top = clamp(physTop, 0, Math.max(0, phys - vp));
    const logicalScrollTop = this.physicalToLogicalScroll(top, vp);
    const visibleStart = this.findIndexAtOffset(logicalScrollTop);
    const visibleEnd = n ? this.findIndexAtOffset(logicalScrollTop + vp) : -1;
    const startIndex = Math.max(0, visibleStart - overscan);
    return {
      physicalHeight: Math.ceil(phys),
      totalLogicalHeight: this.#totalLogical,
      isScaled: this.isScaled,
      logicalScrollTop,
      visibleStart,
      visibleEnd,
      startIndex,
      endIndex: n ? Math.min(n - 1, visibleEnd + overscan) : -1,
      firstRowPhysicalTop: Math.round(top + (this.getRowOffset(startIndex) - logicalScrollTop)),
    };
  }
}
