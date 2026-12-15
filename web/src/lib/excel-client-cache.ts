import type { ExcelFileAnnotationsResponse } from "@/generated/types";
import { buildExcelJsonIndex, type ExcelJsonIndex } from "@/lib/excel-json-index.ts";
import { buildHelperUrl, type Channel, type Locale } from "@/lib/search-url.ts";

export interface ExcelContentCacheEntry {
  readonly key: string;
  readonly filename: string;
  readonly channel: Channel;
  readonly index: ExcelJsonIndex;
  readonly byteLength: number;
}

export interface ExcelLocaleAnnotations {
  readonly key: string;
  readonly filename: string;
  readonly channel: Channel;
  readonly locale: Locale;
  readonly lines: Int32Array;
  readonly keys: readonly string[];
  readonly texts: Readonly<Record<string, string>>;
  readonly lineToIndex: ReadonlyMap<number, number>;
}

interface InflightEntry<T> {
  readonly promise: Promise<T>;
  readonly controller: AbortController;
  waiters: number;
}

const MAX_CONTENT_ENTRIES = 3;
const MAX_CONTENT_BYTES = 24 * 1024 * 1024;
const MAX_ANNOTATION_ENTRIES = 6;

const contentCache = new Map<string, ExcelContentCacheEntry>();
const contentInflight = new Map<string, InflightEntry<ExcelContentCacheEntry>>();
let contentCacheBytes = 0;

const annotationsCache = new Map<string, ExcelLocaleAnnotations>();
const annotationsInflight = new Map<string, InflightEntry<ExcelLocaleAnnotations>>();

export function makeContentCacheKey(shortSha: string, channel: Channel, filename: string): string {
  return `${shortSha}:${channel}:${filename}`;
}

export function makeAnnotationsCacheKey(
  shortSha: string,
  channel: Channel,
  filename: string,
  locale: Locale,
): string {
  return `${shortSha}:${channel}:${filename}:${locale}`;
}

export function getCachedExcelContent(
  shortSha: string,
  channel: Channel,
  filename: string,
): ExcelContentCacheEntry | null {
  const key = makeContentCacheKey(shortSha, channel, filename);
  const hit = contentCache.get(key);
  if (hit === undefined) {
    return null;
  }
  contentCache.delete(key);
  contentCache.set(key, hit);
  return hit;
}

export function getCachedExcelAnnotations(
  shortSha: string,
  channel: Channel,
  filename: string,
  locale: Locale,
): ExcelLocaleAnnotations | null {
  const key = makeAnnotationsCacheKey(shortSha, channel, filename, locale);
  const hit = annotationsCache.get(key);
  if (hit === undefined) {
    return null;
  }
  annotationsCache.delete(key);
  annotationsCache.set(key, hit);
  return hit;
}

function storeContentEntry(entry: ExcelContentCacheEntry): void {
  const existing = contentCache.get(entry.key);
  if (existing !== undefined) {
    contentCacheBytes -= existing.byteLength;
    contentCache.delete(entry.key);
  }
  contentCache.set(entry.key, entry);
  contentCacheBytes += entry.byteLength;
  while (
    contentCache.size > 1 &&
    (contentCache.size > MAX_CONTENT_ENTRIES || contentCacheBytes > MAX_CONTENT_BYTES)
  ) {
    const oldestKey = contentCache.keys().next().value;
    if (oldestKey === undefined || oldestKey === entry.key) {
      break;
    }
    const oldest = contentCache.get(oldestKey);
    if (oldest !== undefined) {
      contentCacheBytes -= oldest.byteLength;
    }
    contentCache.delete(oldestKey);
  }
}

function storeAnnotationsEntry(entry: ExcelLocaleAnnotations): void {
  annotationsCache.delete(entry.key);
  annotationsCache.set(entry.key, entry);
  while (annotationsCache.size > MAX_ANNOTATION_ENTRIES) {
    const oldestKey = annotationsCache.keys().next().value;
    if (oldestKey === undefined || oldestKey === entry.key) {
      break;
    }
    annotationsCache.delete(oldestKey);
  }
}

function awaitWithSignal<T>(
  inflightMap: Map<string, InflightEntry<T>>,
  key: string,
  entry: InflightEntry<T>,
  signal?: AbortSignal,
): Promise<T> {
  if (signal?.aborted) {
    return Promise.reject(new DOMException("Aborted", "AbortError"));
  }
  entry.waiters += 1;
  if (signal === undefined) {
    return entry.promise.then(
      (value) => {
        entry.waiters -= 1;
        return value;
      },
      (err: unknown) => {
        entry.waiters -= 1;
        throw err;
      },
    );
  }
  return new Promise<T>((resolve, reject) => {
    let settled = false;
    const releaseWaiter = (): void => {
      if (settled) {
        return;
      }
      settled = true;
      signal.removeEventListener("abort", onAbort);
      entry.waiters -= 1;
    };
    const onAbort = (): void => {
      if (settled) {
        return;
      }
      releaseWaiter();
      if (entry.waiters <= 0) {
        if (inflightMap.get(key) === entry) {
          inflightMap.delete(key);
        }
        entry.controller.abort();
      }
      reject(new DOMException("Aborted", "AbortError"));
    };
    signal.addEventListener("abort", onAbort, { once: true });
    entry.promise.then(
      (value) => {
        if (settled) {
          return;
        }
        releaseWaiter();
        resolve(value);
      },
      (err: unknown) => {
        if (settled) {
          return;
        }
        releaseWaiter();
        reject(err);
      },
    );
  });
}

export function fetchExcelContent(
  params: {
    readonly shortSha: string;
    readonly channel: Channel;
    readonly filename: string;
  },
  signal?: AbortSignal,
): Promise<ExcelContentCacheEntry> {
  if (signal?.aborted) {
    return Promise.reject(new DOMException("Aborted", "AbortError"));
  }
  const cached = getCachedExcelContent(params.shortSha, params.channel, params.filename);
  if (cached !== null) {
    return Promise.resolve(cached);
  }
  const key = makeContentCacheKey(params.shortSha, params.channel, params.filename);
  const existing = contentInflight.get(key);
  if (existing !== undefined) {
    return awaitWithSignal(contentInflight, key, existing, signal);
  }
  const controller = new AbortController();
  const url = buildHelperUrl(
    "/_internal/excel/content",
    {
      file: params.filename,
      channel: params.channel !== "REL" ? params.channel : undefined,
    },
    params.shortSha,
  );
  const promise = fetch(url, {
    headers: { Accept: "text/plain" },
    signal: controller.signal,
  })
    .then(async (response) => {
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      return await response.text();
    })
    .then((text) => {
      const entry: ExcelContentCacheEntry = {
        key,
        filename: params.filename,
        channel: params.channel,
        index: buildExcelJsonIndex(text),
        byteLength: text.length,
      };
      storeContentEntry(entry);
      return entry;
    })
    .finally(() => {
      if (contentInflight.get(key)?.controller === controller) {
        contentInflight.delete(key);
      }
    });
  const inflight: InflightEntry<ExcelContentCacheEntry> = {
    promise,
    controller,
    waiters: 0,
  };
  contentInflight.set(key, inflight);
  return awaitWithSignal(contentInflight, key, inflight, signal);
}

export function parseAnnotationsPayload(
  key: string,
  payload: ExcelFileAnnotationsResponse,
): ExcelLocaleAnnotations {
  const lines = Int32Array.from(payload.lines);
  const lineToIndex = new Map<number, number>();
  for (let i = 0; i < lines.length; i += 1) {
    lineToIndex.set(lines[i]!, i);
  }
  return {
    key,
    filename: payload.filename,
    channel: payload.channel,
    locale: payload.locale,
    lines,
    keys: payload.keys,
    texts: payload.texts,
    lineToIndex,
  };
}

export function fetchExcelAnnotations(
  params: {
    readonly shortSha: string;
    readonly channel: Channel;
    readonly filename: string;
    readonly locale: Locale;
  },
  signal?: AbortSignal,
): Promise<ExcelLocaleAnnotations> {
  if (signal?.aborted) {
    return Promise.reject(new DOMException("Aborted", "AbortError"));
  }
  const cached = getCachedExcelAnnotations(
    params.shortSha,
    params.channel,
    params.filename,
    params.locale,
  );
  if (cached !== null) {
    return Promise.resolve(cached);
  }
  const key = makeAnnotationsCacheKey(
    params.shortSha,
    params.channel,
    params.filename,
    params.locale,
  );
  const existing = annotationsInflight.get(key);
  if (existing !== undefined) {
    return awaitWithSignal(annotationsInflight, key, existing, signal);
  }
  const controller = new AbortController();
  const url = buildHelperUrl(
    "/_internal/excel/annotations",
    {
      file: params.filename,
      channel: params.channel !== "REL" ? params.channel : undefined,
      locale: params.locale,
    },
    params.shortSha,
  );
  const promise = fetch(url, {
    headers: { Accept: "application/json" },
    signal: controller.signal,
  })
    .then(async (response) => {
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      return (await response.json()) as ExcelFileAnnotationsResponse;
    })
    .then((payload) => {
      const entry = parseAnnotationsPayload(key, payload);
      storeAnnotationsEntry(entry);
      return entry;
    })
    .finally(() => {
      if (annotationsInflight.get(key)?.controller === controller) {
        annotationsInflight.delete(key);
      }
    });
  const inflight: InflightEntry<ExcelLocaleAnnotations> = {
    promise,
    controller,
    waiters: 0,
  };
  annotationsInflight.set(key, inflight);
  return awaitWithSignal(annotationsInflight, key, inflight, signal);
}

export function lookupAnnotationAtLine(
  annotations: ExcelLocaleAnnotations | null,
  lineNo: number,
): { readonly key: string; readonly text: string | null } | null {
  if (annotations === null) {
    return null;
  }
  const idx = annotations.lineToIndex.get(lineNo);
  if (idx === undefined) {
    return null;
  }
  const key = annotations.keys[idx];
  if (key === undefined) {
    return null;
  }
  const text = Object.hasOwn(annotations.texts, key) ? (annotations.texts[key] ?? null) : null;
  return { key, text };
}

export function clearExcelClientCache(): void {
  contentCache.clear();
  contentCacheBytes = 0;
  for (const entry of contentInflight.values()) {
    entry.controller.abort();
  }
  contentInflight.clear();
  annotationsCache.clear();
  for (const entry of annotationsInflight.values()) {
    entry.controller.abort();
  }
  annotationsInflight.clear();
}
