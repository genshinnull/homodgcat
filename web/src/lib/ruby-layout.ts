import type { Attachment } from "svelte/attachments";

export const RUBY_HORIZONTAL_GAP = 8;
const CHECK_MARGIN_PX = 14;
const clamp = (v: number, lo: number, hi: number): number => Math.max(lo, Math.min(hi, v));
const setWrap = (el: HTMLElement, targetW: number): void => {
  el.style.setProperty("--ruby-ws", "normal");
  el.style.setProperty("--ruby-max-w", `${Math.max(1, Math.floor(targetW))}px`);
};

const sumNums = (xs: readonly number[]): number => xs.reduce((a, b) => a + b, 0);

export function solveSinglePlaneIntervals(
  items: readonly { readonly anchorX: number; readonly width: number }[],
  minX: number,
  maxX: number,
  gap = RUBY_HORIZONTAL_GAP,
) {
  if (!items.length) return [];
  const availW = Math.max(0, maxX - minX);
  const widths = items.map((item) => Math.min(item.width, availW));
  const effGap =
    items.length > 1 ? Math.min(gap, (availW - sumNums(widths)) / (items.length - 1)) : gap;
  const lefts = items.map((it, i) => clamp(it.anchorX - widths[i]! / 2, minX, maxX - widths[i]!));

  for (let i = 1; i < items.length; i += 1) {
    const minCurr = lefts[i - 1]! + widths[i - 1]! + effGap;
    if (lefts[i]! < minCurr) {
      const prevBound = i === 1 ? minX : lefts[i - 2]! + widths[i - 2]! + effGap;
      lefts[i - 1] =
        lefts[i - 1]! - Math.min((minCurr - lefts[i]!) / 2, Math.max(0, lefts[i - 1]! - prevBound));
      lefts[i] = lefts[i - 1]! + widths[i - 1]! + effGap;
    }
  }
  const last = items.length - 1;
  if (lefts[last]! + widths[last]! > maxX) {
    lefts[last] = Math.max(minX, maxX - widths[last]!);
    for (let i = last - 1; i >= 0; i -= 1) {
      const maxPrevRight = lefts[i + 1]! - effGap;
      if (lefts[i]! + widths[i]! > maxPrevRight)
        lefts[i] = Math.max(minX, maxPrevRight - widths[i]!);
    }
  }
  for (let i = 1; i < items.length; i += 1) {
    const minCurr = lefts[i - 1]! + widths[i - 1]! + effGap;
    if (lefts[i]! < minCurr) lefts[i] = Math.min(Math.max(minX, maxX - widths[i]!), minCurr);
  }

  return items.map((item, i) => {
    const [left, width] = [lefts[i]!, widths[i]!];
    const right = left + width;
    const roomR = Math.min(maxX, i + 1 < items.length ? lefts[i + 1]! : maxX) - right;
    const roomL = left - Math.max(minX, i > 0 ? lefts[i - 1]! + widths[i - 1]! : minX);
    return {
      left,
      right,
      dx: Math.round((left + width / 2 - item.anchorX) * 10) / 10,
      checkSide: (roomR < CHECK_MARGIN_PX && (roomL >= CHECK_MARGIN_PX || roomL > roomR)
        ? "left"
        : "right") as "right" | "left",
    };
  });
}

function measureAnchorPoint(wrap: HTMLElement) {
  const anchors: readonly (readonly [string, (r: DOMRect) => number])[] = [
    ['[data-ruby-anchor="single"]', (r) => r.left + r.width / 2],
    ["[data-ruby-prefix]", (r) => r.right],
    ["[data-ruby-suffix]", (r) => r.left],
  ];
  for (const [sel, getX] of anchors) {
    const el = wrap.querySelector<HTMLElement>(sel);
    if (el) {
      const r = el.getBoundingClientRect();
      return { anchorX: getX(r), baseY: r.bottom };
    }
  }
  const r = wrap.getBoundingClientRect();
  return { anchorX: r.left + r.width / 2, baseY: r.bottom };
}

function layoutContainerRubies(container: HTMLElement): void {
  const cRect = container.getBoundingClientRect();
  if (cRect.width <= 0) return;
  const wraps = Array.from(container.querySelectorAll<HTMLElement>("[data-ruby-wrap]"));
  if (!wraps.length) return;
  const cs = getComputedStyle(container);
  const minX =
    cRect.left + (parseFloat(cs.paddingLeft) || 0) + (parseFloat(cs.borderLeftWidth) || 0);
  const maxX =
    cRect.right - (parseFloat(cs.paddingRight) || 0) - (parseFloat(cs.borderRightWidth) || 0);
  const availW = maxX - minX;
  if (availW <= 0) return;

  const pairs = wraps.flatMap((wrap) => {
    const floatEl = wrap.querySelector<HTMLElement>("[data-ruby-float]");
    const strutEl = wrap.querySelector<HTMLElement>("[data-ruby-strut]");
    if (!floatEl || !strutEl) return [];
    floatEl.style.setProperty("--ruby-dx", "0px");
    floatEl.style.setProperty("--ruby-ws", "nowrap");
    floatEl.style.setProperty("--ruby-max-w", "none");
    delete floatEl.dataset.checkSide;
    return [{ wrap, floatEl, strutEl }];
  });
  if (!pairs.length) return;

  const measured = pairs.map(({ wrap, floatEl, strutEl }) => {
    const { anchorX, baseY } = measureAnchorPoint(wrap);
    const baseFontPx = parseFloat(getComputedStyle(wrap).fontSize) || 14;
    const naturalW = floatEl.getBoundingClientRect().width;
    const maxSoloW = Math.min(availW, baseFontPx * 15.5);
    if (naturalW > maxSoloW) {
      setWrap(
        floatEl,
        naturalW <= availW * 1.9
          ? Math.min(
              availW,
              Math.max(
                Math.min(availW, baseFontPx * 8.5),
                Math.ceil(naturalW / 2) + baseFontPx * 1.4,
              ),
            )
          : maxSoloW,
      );
    }
    return { floatEl, strutEl, anchorX, baseY, baseFontPx, naturalW };
  });

  const lines: Array<{ y: number; tol: number; items: typeof measured }> = [];
  for (const item of measured) {
    let line = lines.find((c) => Math.abs(c.y - item.baseY) <= c.tol);
    if (!line) lines.push((line = { y: item.baseY, tol: item.baseFontPx * 0.75, items: [] }));
    line.items.push(item);
  }

  for (const line of lines) {
    line.items.sort((a, b) => a.anchorX - b.anchorX);
    const fp = line.items[0]!.baseFontPx;
    const n = line.items.length;
    const gaps = RUBY_HORIZONTAL_GAP * (n - 1);

    if (n > 1) {
      const widthsOf = () => line.items.map((it) => it.floatEl.getBoundingClientRect().width);
      const ws = widthsOf();
      const totalWithGaps = sumNums(ws) + gaps;
      const needsWrap =
        totalWithGaps > availW ||
        line.items.some(
          (it, i) =>
            i + 1 < n &&
            ws[i]! / 2 +
              ws[i + 1]! / 2 +
              RUBY_HORIZONTAL_GAP -
              (line.items[i + 1]!.anchorX - it.anchorX) >
              fp * 1.75,
        );
      if (needsWrap) {
        const cap = (mult: number) => Math.min(availW, fp * mult);
        const slotBudget = Math.max(cap(3.5), Math.floor((availW - gaps) / n));
        line.items.forEach((it, i) => {
          const currW = ws[i]!;
          const prevD = i > 0 ? it.anchorX - line.items[i - 1]!.anchorX : Infinity;
          const nextD = i + 1 < n ? line.items[i + 1]!.anchorX - it.anchorX : Infinity;
          const nbBudget = Math.max(
            cap(4),
            Math.floor(Math.min(prevD, nextD) - RUBY_HORIZONTAL_GAP),
          );
          const halfWrap = Math.min(currW, Math.ceil(it.naturalW / 2) + fp);
          if (currW > nbBudget || totalWithGaps > availW) {
            setWrap(
              it.floatEl,
              totalWithGaps > availW
                ? Math.min(currW, slotBudget, Math.max(cap(3.5), halfWrap))
                : Math.min(currW, availW, Math.max(nbBudget, halfWrap)),
            );
          }
        });
        const rw = widthsOf();
        const rSum = sumNums(rw);
        if (rSum > 0 && rSum + gaps > availW) {
          const scale = Math.max(cap(3.2 * n), availW - gaps) / rSum;
          line.items.forEach((it, i) =>
            setWrap(it.floatEl, Math.max(cap(3.2), Math.floor(rw[i]! * scale))),
          );
        }
      }
    }

    const rects = line.items.map((it) => it.floatEl.getBoundingClientRect());
    const solved = solveSinglePlaneIntervals(
      line.items.map((it, i) => ({ anchorX: it.anchorX, width: rects[i]!.width })),
      minX,
      maxX,
    );
    line.items.forEach((it, i) => {
      const [rect, p] = [rects[i]!, solved[i]!];
      const dx = Math.round(((p.left + p.right) / 2 - (rect.left + rect.width / 2)) * 10) / 10;
      it.floatEl.style.setProperty("--ruby-dx", `${dx}px`);
      if (p.checkSide === "left") it.floatEl.dataset.checkSide = "left";
      it.strutEl.style.setProperty(
        "--ruby-strut-h",
        `${Math.ceil(it.baseFontPx * 1.14 + rect.height + 3)}px`,
      );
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
      const w = container.getBoundingClientRect().width;
      c.lastWidth = w > 0 ? w : 0;
      if (w > 0) layoutContainerRubies(container);
    },
    schedule: () => {
      if (c.refCount <= 0 || c.rafId !== null) return;
      c.rafId = requestAnimationFrame(() => {
        c.rafId = null;
        c.run();
      });
    },
  };
  if (typeof ResizeObserver !== "undefined") {
    c.observer = new ResizeObserver(() => {
      if (Math.abs(container.getBoundingClientRect().width - c.lastWidth) > 0.5) c.schedule();
    });
    c.observer.observe(container);
  }
  return c;
}

const coordinators = new WeakMap<HTMLElement, ReturnType<typeof createCoordinator>>();

export function createRubyLayoutAttachment(
  runs: unknown,
  className: unknown,
  uiLang: unknown,
): Attachment<HTMLElement> {
  void runs;
  void className;
  void uiLang;
  return (root) => {
    if (typeof window === "undefined") return;
    let container: HTMLElement = root;
    for (let curr = root.parentElement; curr !== null; curr = curr.parentElement) {
      const display = getComputedStyle(curr).display;
      if (!display.startsWith("inline") && display !== "contents") {
        container = curr;
        break;
      }
    }
    let coord = coordinators.get(container);
    if (coord) coord.refCount += 1;
    else coordinators.set(container, (coord = createCoordinator(container)));
    coord.run();
    return () => {
      coord.refCount -= 1;
      if (coord.refCount <= 0) {
        if (coord.rafId !== null) cancelAnimationFrame(coord.rafId);
        coord.observer?.disconnect();
        coordinators.delete(container);
      } else {
        coord.schedule();
      }
    };
  };
}
