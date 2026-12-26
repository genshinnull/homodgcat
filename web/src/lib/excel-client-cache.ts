import type { ExcelFileAnnotationsResponse } from "@/generated/types";
import { buildExcelJsonIndex } from "@/lib/excel-json-index.ts";
import { buildHelperUrl, type Channel, type Locale } from "@/lib/search-url.ts";
import { channelQuery } from "@/lib/url.ts";

const abortError = () => new DOMException("Aborted", "AbortError");

const makeContentEntry = (key: string, filename: string, channel: Channel, text: string) => ({
  key,
  filename,
  channel,
  index: buildExcelJsonIndex(text),
  byteLength: text.length,
});

const makeAnnotationsEntry = (key: string, payload: ExcelFileAnnotationsResponse) => {
  const lines = Int32Array.from(payload.lines);
  const lineToIndex = new Map<number, number>();
  for (let i = 0; i < lines.length; i += 1) lineToIndex.set(lines[i]!, i);
  return {
    key,
    filename: payload.filename,
    channel: payload.channel,
    locale: payload.locale,
    lines,
    keys: payload.keys as readonly string[],
    texts: payload.texts as Readonly<Record<string, string>>,
    lineToIndex: lineToIndex as ReadonlyMap<number, number>,
  };
};

export type ExcelContentCacheEntry = ReturnType<typeof makeContentEntry>;
export type ExcelLocaleAnnotations = ReturnType<typeof makeAnnotationsEntry>;

interface InflightEntry<T> {
  readonly promise: Promise<T>;
  readonly controller: AbortController;
  waiters: number;
}

class LruFetchCache<T> {
  readonly #cache = new Map<string, T>();
  readonly #inflight = new Map<string, InflightEntry<T>>();
  readonly #maxEntries: number;
  readonly #maxBytes: number;
  readonly #sizeOf: (value: T) => number;
  #totalBytes = 0;

  constructor(maxEntries: number, maxBytes = Infinity, sizeOf: (v: T) => number = () => 0) {
    this.#maxEntries = maxEntries;
    this.#maxBytes = maxBytes;
    this.#sizeOf = sizeOf;
  }

  get(key: string): T | null {
    const hit = this.#cache.get(key);
    if (hit === undefined) return null;
    this.#cache.delete(key);
    this.#cache.set(key, hit);
    return hit;
  }

  #store(key: string, entry: T): void {
    const prev = this.#cache.get(key);
    if (prev !== undefined) {
      this.#totalBytes -= this.#sizeOf(prev);
      this.#cache.delete(key);
    }
    this.#cache.set(key, entry);
    this.#totalBytes += this.#sizeOf(entry);
    while (
      this.#cache.size > 1 &&
      (this.#cache.size > this.#maxEntries || this.#totalBytes > this.#maxBytes)
    ) {
      const oldestKey = this.#cache.keys().next().value;
      if (oldestKey === undefined || oldestKey === key) break;
      this.#totalBytes -= this.#sizeOf(this.#cache.get(oldestKey)!);
      this.#cache.delete(oldestKey);
    }
  }

  #awaitWithSignal(key: string, entry: InflightEntry<T>, signal?: AbortSignal): Promise<T> {
    if (signal?.aborted) return Promise.reject(abortError());
    entry.waiters += 1;
    if (!signal) {
      return entry.promise.finally(() => {
        entry.waiters -= 1;
      });
    }
    return new Promise<T>((resolve, reject) => {
      const done = (fn: () => void) => {
        signal.removeEventListener("abort", onAbort);
        entry.waiters -= 1;
        fn();
      };
      const onAbort = () =>
        done(() => {
          if (entry.waiters <= 0) {
            if (this.#inflight.get(key) === entry) this.#inflight.delete(key);
            entry.controller.abort();
          }
          reject(abortError());
        });
      signal.addEventListener("abort", onAbort, { once: true });
      entry.promise.then(
        (v) => {
          if (!signal.aborted) done(() => resolve(v));
        },
        (err: unknown) => {
          if (!signal.aborted) done(() => reject(err));
        },
      );
    });
  }

  fetch(
    key: string,
    loader: (signal: AbortSignal) => Promise<T>,
    signal?: AbortSignal,
  ): Promise<T> {
    if (signal?.aborted) return Promise.reject(abortError());
    const cached = this.get(key);
    if (cached !== null) return Promise.resolve(cached);
    const existing = this.#inflight.get(key);
    if (existing) return this.#awaitWithSignal(key, existing, signal);
    const controller = new AbortController();
    const promise = loader(controller.signal)
      .then((entry) => {
        this.#store(key, entry);
        return entry;
      })
      .finally(() => {
        if (this.#inflight.get(key)?.controller === controller) this.#inflight.delete(key);
      });
    const inflight: InflightEntry<T> = { promise, controller, waiters: 0 };
    this.#inflight.set(key, inflight);
    return this.#awaitWithSignal(key, inflight, signal);
  }

  clear(): void {
    this.#cache.clear();
    this.#totalBytes = 0;
    for (const entry of this.#inflight.values()) entry.controller.abort();
    this.#inflight.clear();
  }
}

const contentStore = new LruFetchCache<ExcelContentCacheEntry>(
  3,
  24 * 1024 * 1024,
  (e) => e.byteLength,
);
const annotationsStore = new LruFetchCache<ExcelLocaleAnnotations>(6);

async function fetchOk(url: string, accept: string, signal: AbortSignal): Promise<Response> {
  const res = await fetch(url, { headers: { Accept: accept }, signal });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res;
}

export const getCachedExcelContent = (
  shortSha: string,
  channel: Channel,
  filename: string,
): ExcelContentCacheEntry | null => contentStore.get(`${shortSha}:${channel}:${filename}`);

export const getCachedExcelAnnotations = (
  shortSha: string,
  channel: Channel,
  filename: string,
  locale: Locale,
): ExcelLocaleAnnotations | null =>
  annotationsStore.get(`${shortSha}:${channel}:${filename}:${locale}`);

export function fetchExcelContent(
  p: { readonly shortSha: string; readonly channel: Channel; readonly filename: string },
  signal?: AbortSignal,
): Promise<ExcelContentCacheEntry> {
  const key = `${p.shortSha}:${p.channel}:${p.filename}`;
  const url = buildHelperUrl(
    "/_internal/excel/content",
    { file: p.filename, channel: channelQuery(p.channel) },
    p.shortSha,
  );
  return contentStore.fetch(
    key,
    async (s) =>
      makeContentEntry(
        key,
        p.filename,
        p.channel,
        await (await fetchOk(url, "text/plain", s)).text(),
      ),
    signal,
  );
}

export function fetchExcelAnnotations(
  p: {
    readonly shortSha: string;
    readonly channel: Channel;
    readonly filename: string;
    readonly locale: Locale;
  },
  signal?: AbortSignal,
): Promise<ExcelLocaleAnnotations> {
  const key = `${p.shortSha}:${p.channel}:${p.filename}:${p.locale}`;
  const url = buildHelperUrl(
    "/_internal/excel/annotations",
    { file: p.filename, channel: channelQuery(p.channel), locale: p.locale },
    p.shortSha,
  );
  return annotationsStore.fetch(
    key,
    async (s) =>
      makeAnnotationsEntry(
        key,
        (await (await fetchOk(url, "application/json", s)).json()) as ExcelFileAnnotationsResponse,
      ),
    signal,
  );
}

export function lookupAnnotationAtLine(
  annotations: ExcelLocaleAnnotations | null,
  lineNo: number,
): { readonly key: string; readonly text: string | null } | null {
  const idx = annotations?.lineToIndex.get(lineNo);
  const key = idx !== undefined ? annotations?.keys[idx] : undefined;
  if (!annotations || key === undefined) return null;
  return {
    key,
    text: Object.hasOwn(annotations.texts, key) ? (annotations.texts[key] ?? null) : null,
  };
}

export function clearExcelClientCache(): void {
  contentStore.clear();
  annotationsStore.clear();
}
