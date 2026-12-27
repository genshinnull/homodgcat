import type { Attachment } from "svelte/attachments";

import { clamp } from "@/lib/utils.ts";

export const RUBY_HORIZONTAL_GAP = 8;
const CHECK_MARGIN_PX = 14;
const sum = (xs: readonly number[]) => xs.reduce((a, b) => a + b, 0);
const px = (v: string) => parseFloat(v) || 0;
const rect = (el: Element) => el.getBoundingClientRect();
const css = (el: HTMLElement, k: string, v: string) => el.style.setProperty(k, v);
const setWrap = (el: HTMLElement, w: number) => (
  css(el, "--ruby-ws", "normal"),
  css(el, "--ruby-max-w", `${Math.max(1, Math.floor(w))}px`)
);

export function solveSinglePlaneIntervals(
  items: readonly { readonly anchorX: number; readonly width: number }[],
  minX: number,
  maxX: number,
  gap = RUBY_HORIZONTAL_GAP,
) {
  const n = items.length;
  if (!n) return [];
  const availW = Math.max(0, maxX - minX);
  const widths = items.map((it) => Math.min(it.width, availW));
  const effGap = n > 1 ? Math.min(gap, (availW - sum(widths)) / (n - 1)) : gap;
  const lefts = items.map((it, i) => clamp(it.anchorX - widths[i]! / 2, minX, maxX - widths[i]!));
  for (let i = 1; i < n; i += 1) {
    const minC = lefts[i - 1]! + widths[i - 1]! + effGap;
    if (lefts[i]! >= minC) continue;
    const bound = i === 1 ? minX : lefts[i - 2]! + widths[i - 2]! + effGap;
    lefts[i - 1]! -= Math.min((minC - lefts[i]!) / 2, Math.max(0, lefts[i - 1]! - bound));
    lefts[i] = lefts[i - 1]! + widths[i - 1]! + effGap;
  }
  if (lefts[n - 1]! + widths[n - 1]! > maxX) {
    lefts[n - 1] = Math.max(minX, maxX - widths[n - 1]!);
    for (let i = n - 2; i >= 0; i -= 1) {
      const maxR = lefts[i + 1]! - effGap;
      if (lefts[i]! + widths[i]! > maxR) lefts[i] = Math.max(minX, maxR - widths[i]!);
    }
  }
  for (let i = 1; i < n; i += 1) {
    const minC = lefts[i - 1]! + widths[i - 1]! + effGap;
    if (lefts[i]! < minC) lefts[i] = Math.min(Math.max(minX, maxX - widths[i]!), minC);
  }
  return items.map((it, i) => {
    const [left, width] = [lefts[i]!, widths[i]!];
    const right = left + width;
    const roomR = Math.min(maxX, i + 1 < n ? lefts[i + 1]! : maxX) - right;
    const roomL = left - Math.max(minX, i > 0 ? lefts[i - 1]! + widths[i - 1]! : minX);
    const checkSide: "left" | "right" =
      roomR < CHECK_MARGIN_PX && (roomL >= CHECK_MARGIN_PX || roomL > roomR) ? "left" : "right";
    return { left, right, dx: Math.round((left + width / 2 - it.anchorX) * 10) / 10, checkSide };
  });
}

function measureAnchor(wrap: HTMLElement) {
  const q = (s: string) => wrap.querySelector<HTMLElement>(s);
  const s = q('[data-ruby-anchor="single"]');
  const p = s ? null : q("[data-ruby-prefix]");
  const u = s || p ? null : q("[data-ruby-suffix]");
  const r = rect(s ?? p ?? u ?? wrap);
  return { anchorX: p ? r.right : u ? r.left : r.left + r.width / 2, baseY: r.bottom };
}

interface RawItem {
  readonly wrap: HTMLElement;
  readonly floatEl: HTMLElement;
  readonly strutEl: HTMLElement;
}
interface MeasuredItem extends RawItem {
  readonly anchorX: number;
  readonly baseY: number;
  readonly fp: number;
  readonly natW: number;
}
interface LineGroup {
  readonly y: number;
  readonly tol: number;
  readonly items: MeasuredItem[];
}
interface ContainerState {
  readonly container: HTMLElement;
  readonly minX: number;
  readonly maxX: number;
  readonly availW: number;
  readonly lines: readonly LineGroup[];
  readonly allItems: readonly MeasuredItem[];
}

export function layoutContainersBatch(containers: readonly HTMLElement[]): void {
  const collected: Array<{ container: HTMLElement; raw: RawItem[] }> = [];
  for (const container of containers) {
    const wraps = [...container.querySelectorAll<HTMLElement>("[data-ruby-wrap]")];
    const raw: RawItem[] = [];
    for (const wrap of wraps) {
      const floatEl = wrap.querySelector<HTMLElement>("[data-ruby-float]");
      const strutEl = wrap.querySelector<HTMLElement>("[data-ruby-strut]");
      if (floatEl && strutEl) raw.push({ wrap, floatEl, strutEl });
    }
    if (raw.length) collected.push({ container, raw });
  }
  if (!collected.length) return;

  for (const { raw } of collected) {
    for (const { floatEl } of raw) {
      css(floatEl, "--ruby-dx", "0px");
      css(floatEl, "--ruby-ws", "nowrap");
      css(floatEl, "--ruby-max-w", "none");
      delete floatEl.dataset.checkSide;
    }
  }

  const states: ContainerState[] = [];
  const soloWraps: Array<{ floatEl: HTMLElement; width: number }> = [];
  for (const { container, raw } of collected) {
    const cRect = rect(container);
    if (cRect.width <= 0) continue;
    const cs = getComputedStyle(container);
    const minX = cRect.left + px(cs.paddingLeft) + px(cs.borderLeftWidth);
    const maxX = cRect.right - px(cs.paddingRight) - px(cs.borderRightWidth);
    const availW = maxX - minX;
    if (availW <= 0) continue;
    const measured: MeasuredItem[] = raw.map((r) => {
      const { anchorX, baseY } = measureAnchor(r.wrap);
      const fp = parseFloat(getComputedStyle(r.wrap).fontSize) || 14;
      const natW = rect(r.floatEl).width;
      const maxSolo = Math.min(availW, fp * 15.5);
      if (natW > maxSolo) {
        const twoLine = Math.min(
          availW,
          Math.max(Math.min(availW, fp * 8.5), Math.ceil(natW / 2) + fp * 1.4),
        );
        soloWraps.push({ floatEl: r.floatEl, width: natW <= availW * 1.9 ? twoLine : maxSolo });
      }
      return { ...r, anchorX, baseY, fp, natW };
    });
    const lines: LineGroup[] = [];
    for (const item of measured) {
      let line = lines.find((c) => Math.abs(c.y - item.baseY) <= c.tol);
      if (!line) lines.push((line = { y: item.baseY, tol: item.fp * 0.75, items: [] }));
      line.items.push(item);
    }
    for (const line of lines) line.items.sort((a, b) => a.anchorX - b.anchorX);
    states.push({ container, minX, maxX, availW, lines, allItems: measured });
  }
  if (!states.length) return;

  for (const w of soloWraps) setWrap(w.floatEl, w.width);

  const multiLines: Array<{ state: ContainerState; items: MeasuredItem[]; ws: number[] }> = [];
  for (const state of states) {
    for (const { items } of state.lines) {
      if (items.length <= 1) continue;
      const ws = soloWraps.length
        ? items.map((it) => rect(it.floatEl).width)
        : items.map((it) => it.natW);
      multiLines.push({ state, items, ws });
    }
  }

  const recheckLines: Array<{ state: ContainerState; items: MeasuredItem[] }> = [];
  const multiWraps: Array<{ floatEl: HTMLElement; width: number }> = [];
  for (const { state, items, ws } of multiLines) {
    const [fp, n, availW] = [items[0]!.fp, items.length, state.availW];
    const gaps = RUBY_HORIZONTAL_GAP * (n - 1);
    const totalW = sum(ws) + gaps;
    const overlap = (it: MeasuredItem, i: number) =>
      i + 1 < n &&
      (ws[i]! + ws[i + 1]!) / 2 + RUBY_HORIZONTAL_GAP - (items[i + 1]!.anchorX - it.anchorX) >
        fp * 1.75;
    if (totalW > availW || items.some(overlap)) {
      const cap = (m: number) => Math.min(availW, fp * m);
      const slot = Math.max(cap(3.5), Math.floor((availW - gaps) / n));
      items.forEach((it, i) => {
        const cur = ws[i]!;
        const dist = Math.min(
          i > 0 ? it.anchorX - items[i - 1]!.anchorX : Infinity,
          i + 1 < n ? items[i + 1]!.anchorX - it.anchorX : Infinity,
        );
        const nb = Math.max(cap(4), Math.floor(dist - RUBY_HORIZONTAL_GAP));
        const half = Math.min(cur, Math.ceil(it.natW / 2) + fp);
        if (cur > nb || totalW > availW) {
          multiWraps.push({
            floatEl: it.floatEl,
            width:
              totalW > availW
                ? Math.min(cur, slot, Math.max(cap(3.5), half))
                : Math.min(cur, availW, Math.max(nb, half)),
          });
        }
      });
      recheckLines.push({ state, items });
    }
  }
  for (const w of multiWraps) setWrap(w.floatEl, w.width);

  if (recheckLines.length) {
    const scaleWraps: Array<{ floatEl: HTMLElement; width: number }> = [];
    for (const { state, items } of recheckLines) {
      const [fp, n, availW] = [items[0]!.fp, items.length, state.availW];
      const gaps = RUBY_HORIZONTAL_GAP * (n - 1);
      const rw = items.map((it) => rect(it.floatEl).width);
      const rSum = sum(rw);
      if (rSum > 0 && rSum + gaps > availW) {
        const cap = (m: number) => Math.min(availW, fp * m);
        const scale = Math.max(cap(3.2 * n), availW - gaps) / rSum;
        items.forEach((it, i) =>
          scaleWraps.push({
            floatEl: it.floatEl,
            width: Math.max(cap(3.2), Math.floor(rw[i]! * scale)),
          }),
        );
      }
    }
    for (const w of scaleWraps) setWrap(w.floatEl, w.width);
  }

  const finalPlacements: Array<{
    floatEl: HTMLElement;
    strutEl: HTMLElement;
    dx: number;
    checkSide: "left" | "right";
    strutH: number;
  }> = [];
  for (const state of states) {
    const lineRects = state.lines.map(({ items }) => items.map((it) => rect(it.floatEl)));
    state.lines.forEach(({ items }, li) => {
      const rects = lineRects[li]!;
      const solved = solveSinglePlaneIntervals(
        items.map((it, i) => ({ anchorX: it.anchorX, width: rects[i]!.width })),
        state.minX,
        state.maxX,
      );
      items.forEach((it, i) => {
        const [r, p] = [rects[i]!, solved[i]!];
        const dx = Math.round(((p.left + p.right) / 2 - (r.left + r.width / 2)) * 10) / 10;
        finalPlacements.push({
          floatEl: it.floatEl,
          strutEl: it.strutEl,
          dx,
          checkSide: p.checkSide,
          strutH: Math.ceil(it.fp * 1.14 + r.height + 3),
        });
      });
    });
  }

  for (const pl of finalPlacements) {
    css(pl.floatEl, "--ruby-dx", `${pl.dx}px`);
    if (pl.checkSide === "left") pl.floatEl.dataset.checkSide = "left";
    css(pl.strutEl, "--ruby-strut-h", `${pl.strutH}px`);
  }
}

interface Coordinator {
  refCount: number;
  lastWidth: number;
  observer: ResizeObserver | null;
  container: HTMLElement;
}
const coordinators = new WeakMap<HTMLElement, Coordinator>();
const microQueue = new Set<Coordinator>();
let microScheduled = false;
const rafQueue = new Set<Coordinator>();
let rafId: number | null = null;

function flushCoords(queue: Set<Coordinator>): void {
  const active = [...queue].filter((c) => c.refCount > 0 && c.container.isConnected);
  queue.clear();
  if (!active.length) return;
  const widths = active.map((c) => rect(c.container).width);
  const valid: HTMLElement[] = [];
  active.forEach((c, i) => {
    const w = widths[i]!;
    c.lastWidth = Math.max(0, w);
    if (w > 0) valid.push(c.container);
  });
  if (valid.length) layoutContainersBatch(valid);
}

function enqueueMicro(coord: Coordinator): void {
  microQueue.add(coord);
  if (microScheduled) return;
  microScheduled = true;
  queueMicrotask(() => {
    microScheduled = false;
    flushCoords(microQueue);
  });
}

function enqueueRaf(coord: Coordinator): void {
  rafQueue.add(coord);
  if (rafId !== null) return;
  rafId = requestAnimationFrame(() => {
    rafId = null;
    flushCoords(rafQueue);
  });
}

function createCoordinator(container: HTMLElement): Coordinator {
  const c: Coordinator = { refCount: 1, lastWidth: -1, observer: null, container };
  if (typeof ResizeObserver !== "undefined") {
    c.observer = new ResizeObserver((entries) => {
      const e = entries.at(-1);
      const w = e?.borderBoxSize?.[0]?.inlineSize ?? e?.contentRect.width ?? rect(container).width;
      if (Math.abs(w - c.lastWidth) > 0.5) enqueueRaf(c);
    });
    c.observer.observe(container);
  }
  return c;
}

export function createRubyLayoutAttachment(
  _r: unknown,
  _c: unknown,
  _l: unknown,
): Attachment<HTMLElement> {
  return (root) => {
    if (typeof window === "undefined") return;
    let container = root;
    for (let cur = root.parentElement; cur && container === root; cur = cur.parentElement) {
      const d = getComputedStyle(cur).display;
      if (!d.startsWith("inline") && d !== "contents") container = cur;
    }
    let coord = coordinators.get(container);
    if (coord) coord.refCount += 1;
    else coordinators.set(container, (coord = createCoordinator(container)));
    enqueueMicro(coord);
    return () => {
      if (--coord.refCount > 0) return enqueueRaf(coord);
      microQueue.delete(coord);
      rafQueue.delete(coord);
      coord.observer?.disconnect();
      coordinators.delete(container);
    };
  };
}
