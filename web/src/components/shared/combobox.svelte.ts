export class DebouncedAbort {
  private timer: ReturnType<typeof setTimeout> | null = null;
  private controller: AbortController | null = null;
  cancel = (): void => {
    if (this.timer !== null) clearTimeout(this.timer);
    this.timer = null;
    this.controller?.abort();
    this.controller = null;
  };
  schedule(run: (signal: AbortSignal) => void, delayMs = 180): void {
    this.cancel();
    this.timer = setTimeout(() => {
      this.timer = null;
      run((this.controller = new AbortController()).signal);
    }, delayMs);
  }
}

export const isImeKey = (composing: boolean, e: KeyboardEvent): boolean =>
  composing || e.isComposing || e.keyCode === 229 || e.key === "Process";

export function handleComboboxKeydown(
  event: KeyboardEvent,
  o: {
    composing: boolean;
    open: boolean;
    loading: boolean;
    count: number;
    activeIndex: number;
    canOpen: boolean;
    onOpen: () => void;
    onIndex: (idx: number) => void;
    onPick: (idx: number) => void;
    onClose: () => void;
  },
): void {
  if (isImeKey(o.composing, event)) return;
  if (event.key === "ArrowDown") {
    event.preventDefault();
    if (!o.open && o.canOpen) o.onOpen();
    else if (o.open && o.count > 0) o.onIndex((o.activeIndex + 1) % o.count);
  } else if (event.key === "ArrowUp") {
    event.preventDefault();
    if (o.open && o.count > 0) o.onIndex((o.activeIndex > 0 ? o.activeIndex : o.count) - 1);
  } else if (event.key === "Enter" && o.open && !o.loading && o.activeIndex >= 0) {
    event.preventDefault();
    o.onPick(o.activeIndex);
  } else if (event.key === "Escape" && o.open) {
    event.preventDefault();
    o.onClose();
  }
}
