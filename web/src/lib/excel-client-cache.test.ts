import { afterEach, expect, it, vi } from "vitest";

import * as ec from "@/lib/excel-client-cache.ts";
import { is, same } from "@/test-helpers.ts";

const req = (filename: string) => ({ shortSha: "abc12345", channel: "REL" as const, filename });
const okJson = (body: string) => new Response(body, { status: 200 });
afterEach(() => (ec.clearExcelClientCache(), vi.restoreAllMocks()));

it("caches/deduplicates fetches, enforces LRU eviction, and caches per-locale annotations", async () => {
  const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const url = typeof input === "string" ? input : input.toString();
    if (!url.includes("annotations")) return okJson(`[\n  {"url": "${url}"}\n]`);
    const en = url.includes("locale=EN");
    const texts = en ? { "100": "Furina" } : { "100": "芙宁娜", "200": "水" };
    const value_first_seen_seqs = en ? { "100": 28 } : { "100": 28, "200": 3 };
    const b = { filename: "AvatarExcelConfigData", channel: "REL", locale: en ? "EN" : "CHS" };
    const body = JSON.stringify({
      ...b,
      lines: [4, 9],
      keys: ["100", "200"],
      texts,
      value_first_seen_seqs,
    });
    return new Response(body, { status: 200, headers: { "Content-Type": "application/json" } });
  });
  const pA = [ec.fetchExcelContent(req("TableA")), ec.fetchExcelContent(req("TableA"))] as const;
  const [a1, a2] = await Promise.all(pA);
  same([fetchMock.mock.calls.length, a1 === a2, a1.index.lineCount], [1, true, 3]);
  for (const n of ["TableB", "TableC", "TableD"]) await ec.fetchExcelContent(req(n));
  is(ec.getCachedExcelContent("abc12345", "REL", "TableA"), null);
  expect(ec.getCachedExcelContent("abc12345", "REL", "TableD")).not.toBeNull();
  expect(fetchMock).toHaveBeenCalledTimes(4);
  const av = "AvatarExcelConfigData";
  const chs = await ec.fetchExcelAnnotations({ ...req(av), locale: "CHS" });
  const en = await ec.fetchExcelAnnotations({ ...req(av), locale: "EN" });
  const lk = ec.lookupAnnotationAtLine;
  same(
    [lk(chs, 4), lk(chs, 9), lk(chs, 5)],
    [{ key: "100", text: "芙宁娜" }, { key: "200", text: "水" }, null],
  );
  same(
    [lk(en, 4), lk(en, 9)],
    [
      { key: "100", text: "Furina" },
      { key: "200", text: null },
    ],
  );
  is(ec.getCachedExcelAnnotations("abc12345", "REL", av, "CHS"), chs);
  is(ec.getCachedExcelAnnotations("abc12345", "REL", av, "EN"), en);
  same(chs.valueFirstSeenSeqs, { "100": 28, "200": 3 });
  same(en.valueFirstSeenSeqs, { "100": 28 });
});

it("handles pre-aborted signals, sync re-fetch after abort, and mixed waiters", async () => {
  const ab = new AbortController();
  ab.abort();
  const spy = vi.spyOn(globalThis, "fetch");
  const aborted = { name: "AbortError" };
  await expect(ec.fetchExcelContent(req("NeverFetched"), ab.signal)).rejects.toMatchObject(aborted);
  expect(spy).not.toHaveBeenCalled();
  const resolvers: Array<(res: Response) => void> = [];
  const mkP = (_: unknown, init?: RequestInit) =>
    new Promise<Response>((res, rej) => {
      init?.signal?.addEventListener("abort", () => rej(new DOMException("Aborted", "AbortError")));
      resolvers.push(res);
    });
  spy.mockImplementation(mkP);
  const c1 = new AbortController();
  const r1 = ec.fetchExcelContent(req("RaceTable"), c1.signal);
  c1.abort();
  const r2 = ec.fetchExcelContent(req("RaceTable"), new AbortController().signal);
  await expect(r1).rejects.toMatchObject(aborted);
  is(resolvers.length, 2);
  resolvers[1]?.(okJson('[\n  {"id": 2}\n]'));
  is((await r2).index.lineCount, 3);
  const unsig = ec.fetchExcelContent(req("SharedTable"));
  const c3 = new AbortController();
  const sig = ec.fetchExcelContent(req("SharedTable"), c3.signal);
  c3.abort();
  await expect(sig).rejects.toMatchObject(aborted);
  is(resolvers.length, 3);
  resolvers[2]?.(okJson('[\n  {"id": 99}\n]'));
  is((await unsig).index.lineCount, 3);
});
