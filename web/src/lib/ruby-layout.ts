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

function layoutContainerRubies(container: HTMLElement): void {
  const cRect = rect(container);
  const wraps =
    cRect.width > 0 ? [...container.querySelectorAll<HTMLElement>("[data-ruby-wrap]")] : [];
  if (!wraps.length) return;
  const cs = getComputedStyle(container);
  const minX = cRect.left + px(cs.paddingLeft) + px(cs.borderLeftWidth);
  const maxX = cRect.right - px(cs.paddingRight) - px(cs.borderRightWidth);
  const availW = maxX - minX;
  if (availW <= 0) return;
  const measured = wraps.flatMap((wrap) => {
    const floatEl = wrap.querySelector<HTMLElement>("[data-ruby-float]");
    const strutEl = wrap.querySelector<HTMLElement>("[data-ruby-strut]");
    if (!floatEl || !strutEl) return [];
    css(floatEl, "--ruby-dx", "0px");
    css(floatEl, "--ruby-ws", "nowrap");
    css(floatEl, "--ruby-max-w", "none");
    delete floatEl.dataset.checkSide;
    const { anchorX, baseY } = measureAnchor(wrap);
    const fp = parseFloat(getComputedStyle(wrap).fontSize) || 14;
    const [natW, maxSolo] = [rect(floatEl).width, Math.min(availW, fp * 15.5)];
    if (natW > maxSolo) {
      const twoLine = Math.min(
        availW,
        Math.max(Math.min(availW, fp * 8.5), Math.ceil(natW / 2) + fp * 1.4),
      );
      setWrap(floatEl, natW <= availW * 1.9 ? twoLine : maxSolo);
    }
    return [{ floatEl, strutEl, anchorX, baseY, fp, natW }];
  });
  const lines: Array<{ y: number; tol: number; items: typeof measured }> = [];
  for (const item of measured) {
    let line = lines.find((c) => Math.abs(c.y - item.baseY) <= c.tol);
    if (!line) lines.push((line = { y: item.baseY, tol: item.fp * 0.75, items: [] }));
    line.items.push(item);
  }
  for (const { items } of lines) {
    items.sort((a, b) => a.anchorX - b.anchorX);
    const [fp, n] = [items[0]!.fp, items.length];
    const gaps = RUBY_HORIZONTAL_GAP * (n - 1);
    if (n > 1) {
      const widthsOf = () => items.map((it) => rect(it.floatEl).width);
      const ws = widthsOf();
      const totalW = sum(ws) + gaps;
      const overlap = (it: (typeof items)[number], i: number) =>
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
          if (cur > nb || totalW > availW)
            setWrap(
              it.floatEl,
              totalW > availW
                ? Math.min(cur, slot, Math.max(cap(3.5), half))
                : Math.min(cur, availW, Math.max(nb, half)),
            );
        });
        const rw = widthsOf();
        const rSum = sum(rw);
        if (rSum > 0 && rSum + gaps > availW) {
          const scale = Math.max(cap(3.2 * n), availW - gaps) / rSum;
          items.forEach((it, i) =>
            setWrap(it.floatEl, Math.max(cap(3.2), Math.floor(rw[i]! * scale))),
          );
        }
      }
    }
    const rects = items.map((it) => rect(it.floatEl));
    const solved = solveSinglePlaneIntervals(
      items.map((it, i) => ({ anchorX: it.anchorX, width: rects[i]!.width })),
      minX,
      maxX,
    );
    items.forEach((it, i) => {
      const [r, p] = [rects[i]!, solved[i]!];
      const dx = Math.round(((p.left + p.right) / 2 - (r.left + r.width / 2)) * 10) / 10;
      css(it.floatEl, "--ruby-dx", `${dx}px`);
      if (p.checkSide === "left") it.floatEl.dataset.checkSide = "left";
      css(it.strutEl, "--ruby-strut-h", `${Math.ceil(it.fp * 1.14 + r.height + 3)}px`);
    });
  }
}

function createCoordinator(container: HTMLElement) {
  const c = {
    refCount: 1,
    lastWidth: -1,
    rafId: null as number | null,
    observer: null as ResizeObserver | null,
    run: () => {
      if (c.refCount <= 0) return;
      const w = rect(container).width;
      c.lastWidth = Math.max(0, w);
      if (w > 0) layoutContainerRubies(container);
    },
    schedule: () => {
      if (c.refCount <= 0 || c.rafId !== null) return;
      c.rafId = requestAnimationFrame(() => ((c.rafId = null), c.run()));
    },
  };
  if (typeof ResizeObserver !== "undefined") {
    c.observer = new ResizeObserver(
      () => Math.abs(rect(container).width - c.lastWidth) > 0.5 && c.schedule(),
    );
    c.observer.observe(container);
  }
  return c;
}
const coordinators = new WeakMap<HTMLElement, ReturnType<typeof createCoordinator>>();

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
    coord.run();
    return () => {
      if (--coord.refCount > 0) return coord.schedule();
      if (coord.rafId !== null) cancelAnimationFrame(coord.rafId);
      coord.observer?.disconnect();
      coordinators.delete(container);
    };
  };
}
