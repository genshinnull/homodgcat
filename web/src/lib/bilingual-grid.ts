import type { Attachment } from "svelte/attachments";

const isInteractive = (t: EventTarget | null) =>
  t instanceof Element &&
  t.closest("a, button, input, select, textarea, summary, [role='button']") !== null;
const findRow = (t: EventTarget | null) => {
  const raw =
    t instanceof Element
      ? t.closest<HTMLElement>("[data-bilingual-row]")?.dataset.bilingualRow
      : undefined;
  const n = raw !== undefined ? Number(raw) : Number.NaN;
  return Number.isInteger(n) ? n : null;
};
const hasSelection = () =>
  typeof window !== "undefined" && (window.getSelection()?.toString().length ?? 0) > 0;

export function createBilingualGridAttachment(
  handlers: Readonly<{ onHover: (row: number | null) => void; onTogglePin: (row: number) => void }>,
): Attachment<HTMLDivElement> {
  return (grid) => {
    const ac = new AbortController();
    let down: { row: number; id: number; x: number; y: number; hadSel: boolean } | null = null;
    const isPrimary = (e: PointerEvent) =>
      e.isPrimary && (e.pointerType !== "mouse" || e.button === 0);
    const on = (type: keyof HTMLElementEventMap, fn: (e: PointerEvent) => void) =>
      grid.addEventListener(type, fn as EventListener, { signal: ac.signal });
    on("pointerover", (e) => e.pointerType === "mouse" && handlers.onHover(findRow(e.target)));
    on("pointerleave", (e) => (handlers.onHover(null), e.pointerType === "mouse" && (down = null)));
    on("pointerdown", (e) => {
      const row = isPrimary(e) && !isInteractive(e.target) ? findRow(e.target) : null;
      down =
        row === null
          ? null
          : { row, id: e.pointerId, x: e.clientX, y: e.clientY, hadSel: hasSelection() };
    });
    on("pointerup", (e) => {
      const s = down;
      down = null;
      if (
        s &&
        isPrimary(e) &&
        e.pointerId === s.id &&
        !s.hadSel &&
        !isInteractive(e.target) &&
        findRow(e.target) === s.row &&
        Math.hypot(e.clientX - s.x, e.clientY - s.y) < 6 &&
        !hasSelection()
      )
        handlers.onTogglePin(s.row);
    });
    on("pointercancel", () => (down = null));
    return () => (ac.abort(), (down = null), handlers.onHover(null));
  };
}
