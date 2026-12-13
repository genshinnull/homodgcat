import type { Attachment } from "svelte/attachments";

function isInteractiveTarget(target: EventTarget | null): boolean {
  return (
    target instanceof Element &&
    target.closest("a, button, input, select, textarea, summary, [role='button']") !== null
  );
}

function findRowIndex(target: EventTarget | null): number | null {
  if (!(target instanceof Element)) {
    return null;
  }
  const cell = target.closest<HTMLElement>("[data-bilingual-row]");
  if (cell === null) {
    return null;
  }
  const parsed = Number(cell.dataset.bilingualRow);
  return Number.isInteger(parsed) ? parsed : null;
}

export function createBilingualGridAttachment(handlers: {
  readonly onHover: (row: number | null) => void;
  readonly onTogglePin: (row: number) => void;
}): Attachment<HTMLDivElement> {
  return (grid) => {
    let pointerDown: {
      row: number;
      pointerId: number;
      x: number;
      y: number;
      hadSelection: boolean;
    } | null = null;

    const onPointerOver = (event: PointerEvent): void => {
      if (event.pointerType !== "mouse") {
        return;
      }
      handlers.onHover(findRowIndex(event.target));
    };
    const onPointerLeave = (event: PointerEvent): void => {
      handlers.onHover(null);
      if (event.pointerType === "mouse") {
        pointerDown = null;
      }
    };
    const onPointerDown = (event: PointerEvent): void => {
      if (
        !event.isPrimary ||
        (event.pointerType === "mouse" && event.button !== 0) ||
        isInteractiveTarget(event.target)
      ) {
        pointerDown = null;
        return;
      }
      const row = findRowIndex(event.target);
      if (row === null) {
        pointerDown = null;
        return;
      }
      pointerDown = {
        row,
        pointerId: event.pointerId,
        x: event.clientX,
        y: event.clientY,
        hadSelection:
          typeof window !== "undefined" && (window.getSelection()?.toString().length ?? 0) > 0,
      };
    };
    const onPointerUp = (event: PointerEvent): void => {
      const start = pointerDown;
      pointerDown = null;
      if (
        start === null ||
        !event.isPrimary ||
        event.pointerId !== start.pointerId ||
        (event.pointerType === "mouse" && event.button !== 0) ||
        start.hadSelection ||
        isInteractiveTarget(event.target)
      ) {
        return;
      }
      const row = findRowIndex(event.target);
      if (row === null || row !== start.row) {
        return;
      }
      if (Math.hypot(event.clientX - start.x, event.clientY - start.y) >= 6) {
        return;
      }
      if (typeof window !== "undefined" && (window.getSelection()?.toString().length ?? 0) > 0) {
        return;
      }
      handlers.onTogglePin(row);
    };
    const onPointerCancel = (): void => {
      pointerDown = null;
    };

    grid.addEventListener("pointerover", onPointerOver);
    grid.addEventListener("pointerleave", onPointerLeave);
    grid.addEventListener("pointerdown", onPointerDown);
    grid.addEventListener("pointerup", onPointerUp);
    grid.addEventListener("pointercancel", onPointerCancel);

    return () => {
      grid.removeEventListener("pointerover", onPointerOver);
      grid.removeEventListener("pointerleave", onPointerLeave);
      grid.removeEventListener("pointerdown", onPointerDown);
      grid.removeEventListener("pointerup", onPointerUp);
      grid.removeEventListener("pointercancel", onPointerCancel);
      pointerDown = null;
      handlers.onHover(null);
    };
  };
}
