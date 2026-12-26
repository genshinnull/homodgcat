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
      const ac = new AbortController();
      this.controller = ac;
      run(ac.signal);
    }, delayMs);
  }
}

export const isImeKey = (composing: boolean, e: KeyboardEvent): boolean =>
  composing || e.isComposing || e.keyCode === 229 || e.key === "Process";

export function handleComboboxKeydown(
  event: KeyboardEvent,
  opts: {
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
  if (isImeKey(opts.composing, event)) return;
  if (event.key === "ArrowDown") {
    event.preventDefault();
    if (!opts.open && opts.canOpen) opts.onOpen();
    else if (opts.open && opts.count > 0) opts.onIndex((opts.activeIndex + 1) % opts.count);
  } else if (event.key === "ArrowUp") {
    event.preventDefault();
    if (opts.open && opts.count > 0) {
      opts.onIndex(opts.activeIndex > 0 ? opts.activeIndex - 1 : opts.count - 1);
    }
  } else if (event.key === "Enter" && opts.open && !opts.loading && opts.activeIndex >= 0) {
    event.preventDefault();
    opts.onPick(opts.activeIndex);
  } else if (event.key === "Escape" && opts.open) {
    event.preventDefault();
    opts.onClose();
  }
}
