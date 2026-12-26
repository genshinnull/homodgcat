import type { Attachment } from "svelte/attachments";
import { SvelteSet } from "svelte/reactivity";

export function readStorage(key: string): string | null {
  try {
    return typeof window === "undefined" ? null : window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

export function writeStorage(key: string, value: string | null): boolean {
  if (typeof window === "undefined") return false;
  try {
    if (value === null) window.localStorage.removeItem(key);
    else window.localStorage.setItem(key, value);
    return true;
  } catch {
    return false;
  }
}

export function subscribeStorage(key: string, cb: (value: string | null) => void): () => void {
  if (typeof window === "undefined" || typeof window.addEventListener !== "function")
    return () => {};
  const onStorage = (e: StorageEvent): void => {
    if (e.key === null || e.key === key) cb(e.key === null ? null : e.newValue);
  };
  window.addEventListener("storage", onStorage);
  return () => window.removeEventListener("storage", onStorage);
}

export class ClipboardCopy {
  copiedId = $state<string | null>(null);
  #timer: ReturnType<typeof setTimeout> | null = null;
  #disposed = false;

  isCopied = (id: string): boolean => this.copiedId === id;

  copy = async (id: string, value: string, ms = 1800): Promise<void> => {
    if (this.#disposed || typeof navigator === "undefined" || !navigator.clipboard?.writeText)
      return;
    try {
      await navigator.clipboard.writeText(value);
      if (this.#disposed) return;
      this.copiedId = id;
      if (this.#timer !== null) clearTimeout(this.#timer);
      this.#timer = setTimeout(() => {
        this.#timer = null;
        if (this.copiedId === id) this.copiedId = null;
      }, ms);
    } catch {
      return;
    }
  };

  reset = (): void => {
    if (this.#timer !== null) clearTimeout(this.#timer);
    this.#timer = null;
    this.copiedId = null;
  };

  dispose = (): void => {
    this.#disposed = true;
    this.reset();
  };
}

export function createFetchAttachment<T>(opts: {
  readonly key: () => string | null;
  readonly fetch: (signal: AbortSignal, key: string) => Promise<T>;
  readonly onSuccess: (value: T, key: string) => void;
  readonly onError: (key: string) => void;
  readonly shouldSkip?: (key: string) => boolean;
}): Attachment {
  return () => {
    const key = opts.key();
    if (key === null || opts.shouldSkip?.(key)) return;
    const ac = new AbortController();
    void opts.fetch(ac.signal, key).then(
      (value) => {
        if (!ac.signal.aborted) opts.onSuccess(value, key);
      },
      () => {
        if (!ac.signal.aborted) opts.onError(key);
      },
    );
    return () => ac.abort();
  };
}

export class AsyncResource<T> {
  data = $state.raw<T | null>(null);
  loadedKey = $state<string | null>(null);
  errorKey = $state<string | null>(null);
  #loadingKey = $state<string | null>(null);
  #retry = $state(0);
  loading = $derived(this.#loadingKey !== null);
  error = $derived(this.errorKey !== null);
  #controller: AbortController | null = null;

  isLoaded = (key: string): boolean => this.loadedKey === key;
  isError = (key: string): boolean => this.errorKey === key && this.loadedKey !== key;
  isLoading = (key: string): boolean => this.#loadingKey === key;

  retry = (): void => {
    this.errorKey = null;
    this.#retry += 1;
  };

  abort = (): void => {
    this.#controller?.abort();
    this.#controller = null;
    this.#loadingKey = null;
  };
  dispose = this.abort;

  reset = (): void => {
    this.abort();
    this.data = null;
    this.loadedKey = this.errorKey = null;
  };

  load = async (key: string, fetcher: (signal: AbortSignal) => Promise<T>): Promise<T | null> => {
    this.abort();
    const ac = new AbortController();
    this.#controller = ac;
    this.#loadingKey = key;
    this.errorKey = null;
    try {
      const value = await fetcher(ac.signal);
      if (ac.signal.aborted || this.#controller !== ac) return null;
      this.data = value;
      this.loadedKey = key;
      this.#loadingKey = null;
      return value;
    } catch {
      if (!ac.signal.aborted && this.#controller === ac) {
        this.errorKey = key;
        this.#loadingKey = null;
      }
      return null;
    } finally {
      if (this.#controller === ac) this.#controller = null;
    }
  };

  attach =
    (
      getReq: () => {
        readonly key: string;
        readonly fetch: (signal: AbortSignal) => Promise<T>;
      } | null,
    ): Attachment =>
    () => {
      void this.#retry;
      const req = getReq();
      if (req === null || this.loadedKey === req.key) {
        if (this.#controller) this.abort();
        return;
      }
      void this.load(req.key, req.fetch);
      return () => this.abort();
    };
}

export class SpotlightStepper<K = string> {
  selected = $state.raw<readonly K[]>([]);
  hovered = $state<K | null>(null);
  index = $state(0);
  selectedSet = $derived<ReadonlySet<K>>(new SvelteSet(this.selected));
  active = $derived(this.selected.length > 0);

  constructor(initial: readonly K[] = []) {
    this.selected = initial;
  }

  has = (key: K): boolean => this.selectedSet.has(key);
  safeIndex = (total: number): number =>
    total <= 0 ? 0 : Math.max(0, Math.min(this.index, total - 1));
  setHovered = (key: K | null): void => {
    this.hovered = key;
  };
  setIndex = (idx: number): void => {
    this.index = Math.max(0, idx);
  };
  setSelected = (keys: readonly K[]): void => {
    this.selected = keys;
    this.index = 0;
  };
  toggle = (key: K): boolean => {
    const exists = this.selectedSet.has(key);
    this.selected = exists ? this.selected.filter((x) => x !== key) : [...this.selected, key];
    this.index = 0;
    return !exists;
  };
  clear = (): void => {
    this.selected = [];
    this.hovered = null;
    this.index = 0;
  };
  step = (delta: -1 | 1, total: number): number | null => {
    if (total <= 0) return null;
    return (this.index = (this.safeIndex(total) + delta + total) % total);
  };
}
