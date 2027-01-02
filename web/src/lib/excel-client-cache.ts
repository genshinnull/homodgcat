import type { ExcelFileAnnotationsResponse } from "@/generated/types";
import { buildExcelJsonIndex } from "@/lib/excel-json-index.ts";
import { buildHelperUrl, type Channel, type Locale } from "@/lib/search-url.ts";
import { channelQuery } from "@/lib/url.ts";

const abortErr = () => new DOMException("Aborted", "AbortError");
const makeKey = (sha: string, ch: Channel, file: string, loc?: Locale) =>
  loc ? `${sha}:${ch}:${file}:${loc}` : `${sha}:${ch}:${file}`;
const makeContent = (key: string, filename: string, channel: Channel, text: string) => ({
  key,
  filename,
  channel,
  index: buildExcelJsonIndex(text),
  byteLength: text.length,
});
const makeAnnotations = (key: string, d: ExcelFileAnnotationsResponse) => ({
  key,
  filename: d.filename,
  channel: d.channel,
  locale: d.locale,
  lines: Int32Array.from(d.lines),
  keys: d.keys as readonly string[],
  texts: d.texts as Readonly<Record<string, string>>,
  valueFirstSeenSeqs: (d.value_first_seen_seqs ?? {}) as Readonly<Record<string, number>>,
  lineToIndex: new Map(d.lines.map((ln, i) => [ln, i])) as ReadonlyMap<number, number>,
});
export type ExcelContentCacheEntry = ReturnType<typeof makeContent>;
export type ExcelLocaleAnnotations = ReturnType<typeof makeAnnotations>;
type Inflight<T> = { readonly promise: Promise<T>; readonly ac: AbortController; waiters: number };

function createLruCache<T>(max: number, maxBytes = Infinity, sizeOf: (v: T) => number = () => 0) {
  const [cache, inflight] = [new Map<string, T>(), new Map<string, Inflight<T>>()];
  let bytes = 0;
  const get = (key: string): T | null => {
    const hit = cache.get(key);
    if (hit === undefined) return null;
    cache.delete(key);
    cache.set(key, hit);
    return hit;
  };
  const store = (key: string, entry: T) => {
    const prev = cache.get(key);
    if (prev !== undefined) {
      bytes -= sizeOf(prev);
      cache.delete(key);
    }
    cache.set(key, entry);
    bytes += sizeOf(entry);
    while (cache.size > 1 && (cache.size > max || bytes > maxBytes)) {
      const oldest = cache.keys().next().value!;
      bytes -= sizeOf(cache.get(oldest)!);
      cache.delete(oldest);
    }
  };
  const wait = (key: string, entry: Inflight<T>, signal?: AbortSignal): Promise<T> => {
    if (signal?.aborted) return Promise.reject(abortErr());
    entry.waiters += 1;
    if (!signal) return entry.promise.finally(() => void (entry.waiters -= 1));
    return new Promise<T>((resolve, reject) => {
      const onAbort = () => {
        if (--entry.waiters <= 0) {
          if (inflight.get(key) === entry) inflight.delete(key);
          entry.ac.abort();
        }
        reject(abortErr());
      };
      const wrap =
        <A>(fn: (x: A) => void) =>
        (x: A) => {
          if (signal.aborted) return;
          signal.removeEventListener("abort", onAbort);
          entry.waiters -= 1;
          fn(x);
        };
      signal.addEventListener("abort", onAbort, { once: true });
      entry.promise.then(wrap(resolve), wrap(reject));
    });
  };
  return {
    get,
    fetch(key: string, loader: (s: AbortSignal) => Promise<T>, signal?: AbortSignal): Promise<T> {
      if (signal?.aborted) return Promise.reject(abortErr());
      const cached = get(key);
      if (cached !== null) return Promise.resolve(cached);
      let entry = inflight.get(key);
      if (!entry) {
        const ac = new AbortController();
        const promise = loader(ac.signal)
          .then((e) => (store(key, e), e))
          .finally(() => inflight.get(key)?.ac === ac && inflight.delete(key));
        inflight.set(key, (entry = { promise, ac, waiters: 0 }));
      }
      return wait(key, entry, signal);
    },
    clear: () => (
      cache.clear(),
      (bytes = 0),
      inflight.forEach((e) => e.ac.abort()),
      inflight.clear()
    ),
  };
}

const contentStore = createLruCache<ExcelContentCacheEntry>(
  3,
  24 * 1024 * 1024,
  (e) => e.byteLength,
);
const annStore = createLruCache<ExcelLocaleAnnotations>(6);
const loadRes = async (url: string, accept: string, signal: AbortSignal) => {
  const res = await fetch(url, { headers: { Accept: accept }, signal });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res;
};
export const getCachedExcelContent = (sha: string, ch: Channel, file: string) =>
  contentStore.get(makeKey(sha, ch, file));
export const getCachedExcelAnnotations = (sha: string, ch: Channel, file: string, loc: Locale) =>
  annStore.get(makeKey(sha, ch, file, loc));

type ContentReq = Readonly<{ shortSha: string; channel: Channel; filename: string }>;
export function fetchExcelContent(p: ContentReq, signal?: AbortSignal) {
  const key = makeKey(p.shortSha, p.channel, p.filename);
  const url = buildHelperUrl(
    "/_internal/excel/content",
    { file: p.filename, channel: channelQuery(p.channel) },
    p.shortSha,
  );
  const load = async (s: AbortSignal) =>
    makeContent(key, p.filename, p.channel, await (await loadRes(url, "text/plain", s)).text());
  return contentStore.fetch(key, load, signal);
}
export function fetchExcelAnnotations(
  p: ContentReq & { readonly locale: Locale },
  signal?: AbortSignal,
) {
  const key = makeKey(p.shortSha, p.channel, p.filename, p.locale);
  const q = { file: p.filename, channel: channelQuery(p.channel), locale: p.locale };
  const url = buildHelperUrl("/_internal/excel/annotations", q, p.shortSha);
  const load = async (s: AbortSignal) =>
    makeAnnotations(
      key,
      (await (await loadRes(url, "application/json", s)).json()) as ExcelFileAnnotationsResponse,
    );
  return annStore.fetch(key, load, signal);
}
export function lookupAnnotationAtLine(ann: ExcelLocaleAnnotations | null, lineNo: number) {
  const idx = ann?.lineToIndex.get(lineNo);
  const key = idx !== undefined ? ann?.keys[idx] : undefined;
  return !ann || key === undefined
    ? null
    : { key, text: Object.hasOwn(ann.texts, key) ? (ann.texts[key] ?? null) : null };
}
export const clearExcelClientCache = () => (contentStore.clear(), annStore.clear());
