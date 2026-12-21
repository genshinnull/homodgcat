import type { Attachment } from "svelte/attachments";

export interface IntervalSpec {
  readonly anchorX: number;
  readonly width: number;
}

export interface SolvedInterval {
  readonly left: number;
  readonly right: number;
  readonly dx: number;
  readonly checkSide: "right" | "left";
}

export const RUBY_HORIZONTAL_GAP = 8;
const CHECK_MARGIN_PX = 14;

export function solveSinglePlaneIntervals(
  items: readonly IntervalSpec[],
  minX: number,
  maxX: number,
  gap = RUBY_HORIZONTAL_GAP,
): SolvedInterval[] {
  if (items.length === 0) {
    return [];
  }
  const availW = Math.max(0, maxX - minX);
  const widths = items.map((item) => Math.min(item.width, availW));
  const sumWidths = widths.reduce((sum, w) => sum + w, 0);
  const effectiveGap =
    items.length > 1 ? Math.min(gap, (availW - sumWidths) / (items.length - 1)) : gap;

  const lefts = items.map((item, i) => {
    const w = widths[i]!;
    const ideal = item.anchorX - w / 2;
    return Math.max(minX, Math.min(maxX - w, ideal));
  });

  for (let i = 1; i < items.length; i += 1) {
    const prevRight = lefts[i - 1]! + widths[i - 1]!;
    const minCurr = prevRight + effectiveGap;
    if (lefts[i]! < minCurr) {
      const overlap = minCurr - lefts[i]!;
      const prevBound = i === 1 ? minX : lefts[i - 2]! + widths[i - 2]! + effectiveGap;
      const pullPrev = Math.min(overlap / 2, Math.max(0, lefts[i - 1]! - prevBound));
      lefts[i - 1] = lefts[i - 1]! - pullPrev;
      lefts[i] = lefts[i - 1]! + widths[i - 1]! + effectiveGap;
    }
  }

  const last = items.length - 1;
  if (lefts[last]! + widths[last]! > maxX) {
    lefts[last] = Math.max(minX, maxX - widths[last]!);
    for (let i = last - 1; i >= 0; i -= 1) {
      const maxPrevRight = lefts[i + 1]! - effectiveGap;
      if (lefts[i]! + widths[i]! > maxPrevRight) {
        lefts[i] = Math.max(minX, maxPrevRight - widths[i]!);
      }
    }
  }

  for (let i = 1; i < items.length; i += 1) {
    const minCurr = lefts[i - 1]! + widths[i - 1]! + effectiveGap;
    if (lefts[i]! < minCurr) {
      lefts[i] = Math.min(Math.max(minX, maxX - widths[i]!), minCurr);
    }
  }

  return items.map((item, i) => {
    const left = lefts[i]!;
    const width = widths[i]!;
    const right = left + width;
    const dx = Math.round((left + width / 2 - item.anchorX) * 10) / 10;
    const nextLeft = i + 1 < items.length ? lefts[i + 1]! : maxX;
    const roomRight = Math.min(maxX, nextLeft) - right;
    const prevRight = i > 0 ? lefts[i - 1]! + widths[i - 1]! : minX;
    const roomLeft = left - Math.max(minX, prevRight);
    const checkSide: "right" | "left" =
      roomRight < CHECK_MARGIN_PX && (roomLeft >= CHECK_MARGIN_PX || roomLeft > roomRight)
        ? "left"
        : "right";
    return { left, right, dx, checkSide };
  });
}

function findBlockContainer(root: HTMLElement): HTMLElement {
  let curr: HTMLElement | null = root.parentElement;
  while (curr !== null) {
    const display = getComputedStyle(curr).display;
    if (!display.startsWith("inline") && display !== "contents") {
      return curr;
    }
    curr = curr.parentElement;
  }
  return root;
}

interface MeasuredRuby {
  readonly wrap: HTMLElement;
  readonly floatEl: HTMLElement;
  readonly strutEl: HTMLElement;
  readonly anchorX: number;
  readonly baseY: number;
  readonly baseFontPx: number;
  readonly naturalW: number;
}

function measureAnchorPoint(wrap: HTMLElement): {
  readonly anchorX: number;
  readonly baseY: number;
} {
  const single = wrap.querySelector<HTMLElement>('[data-ruby-anchor="single"]');
  if (single !== null) {
    const rect = single.getBoundingClientRect();
    return { anchorX: rect.left + rect.width / 2, baseY: rect.bottom };
  }
  const prefix = wrap.querySelector<HTMLElement>("[data-ruby-prefix]");
  if (prefix !== null) {
    const rect = prefix.getBoundingClientRect();
    return { anchorX: rect.right, baseY: rect.bottom };
  }
  const suffix = wrap.querySelector<HTMLElement>("[data-ruby-suffix]");
  if (suffix !== null) {
    const rect = suffix.getBoundingClientRect();
    return { anchorX: rect.left, baseY: rect.bottom };
  }
  const rect = wrap.getBoundingClientRect();
  return { anchorX: rect.left + rect.width / 2, baseY: rect.bottom };
}

export function layoutContainerRubies(container: HTMLElement): void {
  const containerRect = container.getBoundingClientRect();
  if (containerRect.width <= 0) {
    return;
  }

  const wraps = Array.from(container.querySelectorAll<HTMLElement>("[data-ruby-wrap]"));
  if (wraps.length === 0) {
    return;
  }

  const containerStyle = getComputedStyle(container);
  const insetLeft =
    (parseFloat(containerStyle.paddingLeft) || 0) +
    (parseFloat(containerStyle.borderLeftWidth) || 0);
  const insetRight =
    (parseFloat(containerStyle.paddingRight) || 0) +
    (parseFloat(containerStyle.borderRightWidth) || 0);
  const minX = containerRect.left + insetLeft;
  const maxX = containerRect.right - insetRight;
  const availW = maxX - minX;
  if (availW <= 0) {
    return;
  }

  const pairs: Array<{ wrap: HTMLElement; floatEl: HTMLElement; strutEl: HTMLElement }> = [];
  for (const wrap of wraps) {
    const floatEl = wrap.querySelector<HTMLElement>("[data-ruby-float]");
    const strutEl = wrap.querySelector<HTMLElement>("[data-ruby-strut]");
    if (floatEl === null || strutEl === null) {
      continue;
    }
    floatEl.style.setProperty("--ruby-dx", "0px");
    floatEl.style.setProperty("--ruby-ws", "nowrap");
    floatEl.style.setProperty("--ruby-max-w", "none");
    delete floatEl.dataset.checkSide;
    pairs.push({ wrap, floatEl, strutEl });
  }

  if (pairs.length === 0) {
    return;
  }

  const measured: MeasuredRuby[] = pairs.map(({ wrap, floatEl, strutEl }) => {
    const { anchorX, baseY } = measureAnchorPoint(wrap);
    const rr = floatEl.getBoundingClientRect();
    const baseFontPx = parseFloat(getComputedStyle(wrap).fontSize) || 14;
    return {
      wrap,
      floatEl,
      strutEl,
      anchorX,
      baseY,
      baseFontPx,
      naturalW: rr.width,
    };
  });

  for (const item of measured) {
    const maxSoloW = Math.min(availW, item.baseFontPx * 15.5);
    if (item.naturalW > maxSoloW) {
      const targetW =
        item.naturalW <= availW * 1.9
          ? Math.min(
              availW,
              Math.max(
                Math.min(availW, item.baseFontPx * 8.5),
                Math.ceil(item.naturalW / 2) + item.baseFontPx * 1.4,
              ),
            )
          : maxSoloW;
      item.floatEl.style.setProperty("--ruby-ws", "normal");
      item.floatEl.style.setProperty("--ruby-max-w", `${Math.max(1, Math.floor(targetW))}px`);
    }
  }

  const lines: Array<{ y: number; tol: number; items: MeasuredRuby[] }> = [];
  for (const item of measured) {
    let line = lines.find((candidate) => Math.abs(candidate.y - item.baseY) <= candidate.tol);
    if (line === undefined) {
      line = { y: item.baseY, tol: item.baseFontPx * 0.75, items: [] };
      lines.push(line);
    }
    line.items.push(item);
  }

  for (const line of lines) {
    line.items.sort((a, b) => a.anchorX - b.anchorX);
    const lineFontPx = line.items[0]!.baseFontPx;
    const gentleNudgeOverlap = lineFontPx * 1.75;

    if (line.items.length > 1) {
      const widths = line.items.map((item) => item.floatEl.getBoundingClientRect().width);
      const totalWithGaps =
        widths.reduce((sum, w) => sum + w, 0) + RUBY_HORIZONTAL_GAP * (line.items.length - 1);
      let needsWrapPass = totalWithGaps > availW;

      if (!needsWrapPass) {
        for (let i = 0; i < line.items.length - 1; i += 1) {
          const leftHalf = widths[i]! / 2;
          const rightHalf = widths[i + 1]! / 2;
          const dist = line.items[i + 1]!.anchorX - line.items[i]!.anchorX;
          const overlap = leftHalf + rightHalf + RUBY_HORIZONTAL_GAP - dist;
          if (overlap > gentleNudgeOverlap) {
            needsWrapPass = true;
            break;
          }
        }
      }

      if (needsWrapPass) {
        const slotBudget = Math.max(
          Math.min(availW, lineFontPx * 3.5),
          Math.floor((availW - RUBY_HORIZONTAL_GAP * (line.items.length - 1)) / line.items.length),
        );
        for (let i = 0; i < line.items.length; i += 1) {
          const item = line.items[i]!;
          const currW = widths[i]!;
          const prevDist =
            i > 0 ? item.anchorX - line.items[i - 1]!.anchorX : Number.POSITIVE_INFINITY;
          const nextDist =
            i + 1 < line.items.length
              ? line.items[i + 1]!.anchorX - item.anchorX
              : Number.POSITIVE_INFINITY;
          const neighborBudget = Math.max(
            Math.min(availW, lineFontPx * 4),
            Math.floor(Math.min(prevDist, nextDist) - RUBY_HORIZONTAL_GAP),
          );
          const halfWrap = Math.min(currW, Math.ceil(item.naturalW / 2) + lineFontPx);
          if (currW > neighborBudget || totalWithGaps > availW) {
            const targetW =
              totalWithGaps > availW
                ? Math.min(
                    currW,
                    slotBudget,
                    Math.max(Math.min(availW, lineFontPx * 3.5), halfWrap),
                  )
                : Math.min(currW, availW, Math.max(neighborBudget, halfWrap));
            item.floatEl.style.setProperty("--ruby-ws", "normal");
            item.floatEl.style.setProperty("--ruby-max-w", `${Math.max(1, Math.floor(targetW))}px`);
          }
        }

        const remeasured = line.items.map((item) => item.floatEl.getBoundingClientRect().width);
        const remeasuredSum = remeasured.reduce((sum, w) => sum + w, 0);
        const remeasuredTotal = remeasuredSum + RUBY_HORIZONTAL_GAP * (line.items.length - 1);
        if (remeasuredTotal > availW && remeasuredSum > 0) {
          const usableW = Math.max(
            Math.min(availW, lineFontPx * 3.2 * line.items.length),
            availW - RUBY_HORIZONTAL_GAP * (line.items.length - 1),
          );
          const scale = usableW / remeasuredSum;
          for (let i = 0; i < line.items.length; i += 1) {
            const item = line.items[i]!;
            const capW = Math.max(
              Math.min(availW, lineFontPx * 3.2),
              Math.floor(remeasured[i]! * scale),
            );
            item.floatEl.style.setProperty("--ruby-ws", "normal");
            item.floatEl.style.setProperty("--ruby-max-w", `${Math.max(1, capW)}px`);
          }
        }
      }
    }

    const finalRects = line.items.map((item) => item.floatEl.getBoundingClientRect());
    const solved = solveSinglePlaneIntervals(
      line.items.map((item, i) => ({
        anchorX: item.anchorX,
        width: finalRects[i]!.width,
      })),
      minX,
      maxX,
    );

    for (let i = 0; i < line.items.length; i += 1) {
      const item = line.items[i]!;
      const rect = finalRects[i]!;
      const placement = solved[i]!;
      const currentCenter = rect.left + rect.width / 2;
      const targetCenter = (placement.left + placement.right) / 2;
      const dx = Math.round((targetCenter - currentCenter) * 10) / 10;
      item.floatEl.style.setProperty("--ruby-dx", `${dx}px`);
      if (placement.checkSide === "left") {
        item.floatEl.dataset.checkSide = "left";
      }
      const strutPx = Math.ceil(item.baseFontPx * 1.14 + rect.height + 3);
      item.strutEl.style.setProperty("--ruby-strut-h", `${strutPx}px`);
    }
  }
}

interface ContainerCoordinator {
  refCount: number;
  lastWidth: number;
  rafId: number | null;
  observer: ResizeObserver | null;
  run: () => void;
  schedule: () => void;
}

const containerCoordinators = new WeakMap<HTMLElement, ContainerCoordinator>();

function acquireCoordinator(container: HTMLElement): ContainerCoordinator {
  const existing = containerCoordinators.get(container);
  if (existing !== undefined) {
    existing.refCount += 1;
    return existing;
  }

  const coordinator: ContainerCoordinator = {
    refCount: 1,
    lastWidth: -1,
    rafId: null,
    observer: null,
    run: () => {
      if (coordinator.refCount <= 0) {
        return;
      }
      const width = container.getBoundingClientRect().width;
      if (width <= 0) {
        coordinator.lastWidth = 0;
        return;
      }
      coordinator.lastWidth = width;
      layoutContainerRubies(container);
    },
    schedule: () => {
      if (coordinator.refCount <= 0 || coordinator.rafId !== null) {
        return;
      }
      coordinator.rafId = requestAnimationFrame(() => {
        coordinator.rafId = null;
        coordinator.run();
      });
    },
  };

  if (typeof ResizeObserver !== "undefined") {
    coordinator.observer = new ResizeObserver(() => {
      const nextWidth = container.getBoundingClientRect().width;
      if (Math.abs(nextWidth - coordinator.lastWidth) <= 0.5) {
        return;
      }
      coordinator.schedule();
    });
    coordinator.observer.observe(container);
  }

  containerCoordinators.set(container, coordinator);
  return coordinator;
}

function releaseCoordinator(container: HTMLElement, coordinator: ContainerCoordinator): void {
  coordinator.refCount -= 1;
  if (coordinator.refCount <= 0) {
    if (coordinator.rafId !== null) {
      cancelAnimationFrame(coordinator.rafId);
      coordinator.rafId = null;
    }
    coordinator.observer?.disconnect();
    coordinator.observer = null;
    containerCoordinators.delete(container);
    return;
  }
  coordinator.schedule();
}

export function createRubyLayoutAttachment(
  runs: unknown,
  className: unknown,
  uiLang: unknown,
): Attachment<HTMLElement> {
  void runs;
  void className;
  void uiLang;
  return (root) => {
    if (typeof window === "undefined") {
      return;
    }
    const container = findBlockContainer(root);
    const coordinator = acquireCoordinator(container);
    coordinator.run();
    return () => {
      releaseCoordinator(container, coordinator);
    };
  };
}
