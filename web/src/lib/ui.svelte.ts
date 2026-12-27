import type { Attachment } from "svelte/attachments";
import { SvelteSet } from "svelte/reactivity";

import { clamp } from "@/lib/utils.ts";

function withStorage<T>(fallback: T, fn: (s: Storage) => T): T {
  try {
    return typeof window === "undefined" ? fallback : fn(window.localStorage);
  } catch {
    return fallback;
  }
}
export const readStorage = (key: string) => withStorage<string | null>(null, (s) => s.getItem(key));
export const writeStorage = (key: string, value: string | null) =>
  withStorage(false, (s) => (value === null ? s.removeItem(key) : s.setItem(key, value), true));
export function subscribeStorage(key: string, cb: (value: string | null) => void): () => void {
  if (typeof window === "undefined" || typeof window.addEventListener !== "function")
    return () => {};
  const on = (e: StorageEvent) =>
    (e.key === null || e.key === key) && cb(e.key === null ? null : e.newValue);
  window.addEventListener("storage", on);
  return () => window.removeEventListener("storage", on);
}

export class ClipboardCopy {
  copiedId = $state<string | null>(null);
  #timer: ReturnType<typeof setTimeout> | undefined;
  #disposed = false;
  isCopied = (id: string) => this.copiedId === id;
  reset = () => (clearTimeout(this.#timer), (this.#timer = undefined), (this.copiedId = null));
  dispose = () => ((this.#disposed = true), this.reset());
  copy = async (id: string, value: string, ms = 1800): Promise<void> => {
    const write = typeof navigator === "undefined" ? undefined : navigator.clipboard?.writeText;
    if (this.#disposed || !write) return;
    try {
      await navigator.clipboard.writeText(value);
      if (this.#disposed) return;
      this.copiedId = id;
      clearTimeout(this.#timer);
      this.#timer = setTimeout(() => {
        this.#timer = undefined;
        if (this.copiedId === id) this.copiedId = null;
      }, ms);
    } catch {
      return;
    }
  };
}

type FetchReq<T> = Readonly<{ key: string; fetch: (s: AbortSignal) => Promise<T> }>;
export class AsyncResource<T> {
  data = $state.raw<T | null>(null);
  loadedKey = $state<string | null>(null);
  errorKey = $state<string | null>(null);
  #loadingKey = $state<string | null>(null);
  #retry = $state(0);
  loading = $derived(this.#loadingKey !== null);
  error = $derived(this.errorKey !== null);
  #ac: AbortController | null = null;
  isLoaded = (k: string) => this.loadedKey === k;
  isError = (k: string) => this.errorKey === k && this.loadedKey !== k;
  isLoading = (k: string) => this.#loadingKey === k;
  retry = () => ((this.errorKey = null), (this.#retry += 1));
  abort = () => (this.#ac?.abort(), (this.#ac = this.#loadingKey = null));
  dispose = this.abort;
  reset = () => (this.abort(), (this.data = this.loadedKey = this.errorKey = null));
  load = async (key: string, fetcher: (signal: AbortSignal) => Promise<T>): Promise<T | null> => {
    this.abort();
    const ac = (this.#ac = new AbortController());
    this.#loadingKey = key;
    this.errorKey = null;
    try {
      const value = await fetcher(ac.signal);
      if (ac.signal.aborted || this.#ac !== ac) return null;
      this.data = value;
      this.loadedKey = key;
      return value;
    } catch {
      if (!ac.signal.aborted && this.#ac === ac) this.errorKey = key;
      return null;
    } finally {
      if (this.#ac === ac) this.#ac = this.#loadingKey = null;
    }
  };
  attach =
    (getReq: () => FetchReq<T> | null): Attachment =>
    () => {
      void this.#retry;
      const req = getReq();
      if (req === null || this.loadedKey === req.key) {
        if (this.#ac) this.abort();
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
  has = (k: K) => this.selectedSet.has(k);
  safeIndex = (total: number) => (total <= 0 ? 0 : clamp(this.index, 0, total - 1));
  setHovered = (k: K | null) => void (this.hovered = k);
  setIndex = (idx: number) => void (this.index = Math.max(0, idx));
  setSelected = (keys: readonly K[]) => ((this.selected = keys), (this.index = 0));
  toggle = (k: K): boolean => {
    const exists = this.selectedSet.has(k);
    this.selected = exists ? this.selected.filter((x) => x !== k) : [...this.selected, k];
    this.index = 0;
    return !exists;
  };
  clear = () => ((this.selected = []), (this.hovered = null), (this.index = 0));
  step = (delta: -1 | 1, total: number): number | null =>
    total <= 0 ? null : (this.index = (this.safeIndex(total) + delta + total) % total);
}

type SchedulerWithYield = { yield?: () => Promise<void> };
export function yieldToMain(): Promise<void> {
  const sched = (globalThis as { scheduler?: SchedulerWithYield }).scheduler;
  if (typeof sched?.yield === "function") return sched.yield();
  return new Promise((resolve) => setTimeout(resolve, 0));
}

export class DebouncedValue<T> {
  value = $state.raw<T>(undefined as T);
  #timer: ReturnType<typeof setTimeout> | undefined;
  readonly #delayMs: number;
  constructor(initial: T, delayMs = 135) {
    this.value = initial;
    this.#delayMs = delayMs;
  }
  set = (next: T): void => {
    clearTimeout(this.#timer);
    if (next === this.value) {
      this.#timer = undefined;
      return;
    }
    this.#timer = setTimeout(() => {
      this.#timer = undefined;
      this.value = next;
    }, this.#delayMs);
  };
  flush = (next: T): void => {
    clearTimeout(this.#timer);
    this.#timer = undefined;
    this.value = next;
  };
  dispose = (): void => {
    clearTimeout(this.#timer);
    this.#timer = undefined;
  };
}

export class ChunkedListController {
  limit = $state(80);
  #streaming = $state(false);
  streaming = $derived(this.#streaming);
  readonly #initialCount: number;
  readonly #batchSize: number;
  #gen = 0;
  #rafId: number | null = null;
  #lastTotal = -1;
  #lastKey: string | number | undefined;
  #disposed = false;

  constructor(initialCount = 80, batchSize = 80) {
    this.#initialCount = Math.max(1, initialCount);
    this.#batchSize = Math.max(1, batchSize);
    this.limit = this.#initialCount;
  }
  #clearFrame(): void {
    if (this.#rafId !== null && typeof cancelAnimationFrame === "function") {
      cancelAnimationFrame(this.#rafId);
    }
    this.#rafId = null;
  }
  #nextFrame(): Promise<void> {
    if (typeof requestAnimationFrame !== "function") return yieldToMain();
    return new Promise((resolve) => {
      this.#rafId = requestAnimationFrame(() => {
        this.#rafId = null;
        resolve();
      });
    });
  }
  cancel = (): void => {
    this.#gen += 1;
    this.#clearFrame();
    this.#streaming = false;
  };
  dispose = (): void => {
    this.#disposed = true;
    this.cancel();
  };
  sync = (total: number, resetKey?: string | number): void => {
    const safeTotal = Math.max(0, total);
    if (safeTotal === this.#lastTotal && resetKey === this.#lastKey) return;
    this.#lastTotal = safeTotal;
    this.#lastKey = resetKey;
    this.cancel();
    const initial = Math.min(safeTotal, this.#initialCount);
    this.limit = initial;
    if (safeTotal <= initial || this.#disposed) return;
    const gen = this.#gen;
    this.#streaming = true;
    const run = async (): Promise<void> => {
      let cur = initial;
      while (!this.#disposed && this.#gen === gen && cur < safeTotal) {
        await this.#nextFrame();
        if (this.#disposed || this.#gen !== gen) return;
        await yieldToMain();
        if (this.#disposed || this.#gen !== gen) return;
        cur = Math.min(safeTotal, cur + this.#batchSize);
        this.limit = cur;
      }
      if (this.#gen === gen) this.#streaming = false;
    };
    void run();
  };
  slice = <T>(items: readonly T[]): readonly T[] =>
    items.length <= this.limit ? items : items.slice(0, this.limit);
  attach =
    (getTotal: () => number, getResetKey?: () => string | number): Attachment =>
    () => {
      this.sync(getTotal(), getResetKey?.());
      return () => this.cancel();
    };
}
