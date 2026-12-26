import type { Attachment } from "svelte/attachments";

const isInteractive = (target: EventTarget | null): boolean =>
  target instanceof Element &&
  target.closest("a, button, input, select, textarea, summary, [role='button']") !== null;

const findRow = (target: EventTarget | null): number | null => {
  const cell =
    target instanceof Element ? target.closest<HTMLElement>("[data-bilingual-row]") : null;
  if (!cell) return null;
  const parsed = Number(cell.dataset.bilingualRow);
  return Number.isInteger(parsed) ? parsed : null;
};

const hasSelection = (): boolean =>
  typeof window !== "undefined" && (window.getSelection()?.toString().length ?? 0) > 0;

export function createBilingualGridAttachment(handlers: {
  readonly onHover: (row: number | null) => void;
  readonly onTogglePin: (row: number) => void;
}): Attachment<HTMLDivElement> {
  return (grid) => {
    const ac = new AbortController();
    let down: { row: number; id: number; x: number; y: number; hadSel: boolean } | null = null;
    const isPrimaryClick = (e: PointerEvent) =>
      e.isPrimary && (e.pointerType !== "mouse" || e.button === 0);

    const on = (type: keyof HTMLElementEventMap, fn: (e: PointerEvent) => void) =>
      grid.addEventListener(type, fn as EventListener, { signal: ac.signal });

    on("pointerover", (e) => {
      if (e.pointerType === "mouse") handlers.onHover(findRow(e.target));
    });
    on("pointerleave", (e) => {
      handlers.onHover(null);
      if (e.pointerType === "mouse") down = null;
    });
    on("pointerdown", (e) => {
      const row = isPrimaryClick(e) && !isInteractive(e.target) ? findRow(e.target) : null;
      down =
        row === null
          ? null
          : { row, id: e.pointerId, x: e.clientX, y: e.clientY, hadSel: hasSelection() };
    });
    on("pointerup", (e) => {
      const start = down;
      down = null;
      if (
        start &&
        isPrimaryClick(e) &&
        e.pointerId === start.id &&
        !start.hadSel &&
        !isInteractive(e.target) &&
        findRow(e.target) === start.row &&
        Math.hypot(e.clientX - start.x, e.clientY - start.y) < 6 &&
        !hasSelection()
      ) {
        handlers.onTogglePin(start.row);
      }
    });
    on("pointercancel", () => {
      down = null;
    });

    return () => {
      ac.abort();
      down = null;
      handlers.onHover(null);
    };
  };
}
