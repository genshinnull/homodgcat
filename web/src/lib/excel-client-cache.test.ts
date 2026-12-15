import { afterEach, describe, expect, it, vi } from "vitest";

import {
  clearExcelClientCache,
  fetchExcelAnnotations,
  fetchExcelContent,
  getCachedExcelAnnotations,
  getCachedExcelContent,
  lookupAnnotationAtLine,
} from "@/lib/excel-client-cache.ts";

describe("excel-client-cache", () => {
  afterEach(() => {
    clearExcelClientCache();
    vi.restoreAllMocks();
  });

  it("caches and deduplicates concurrent content fetches and enforces LRU eviction", async () => {
    let calls = 0;
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      calls += 1;
      const url = typeof input === "string" ? input : input.toString();
      return new Response(`[\n  {"url": "${url}"}\n]`, { status: 200 });
    });

    const [a1, a2] = await Promise.all([
      fetchExcelContent({ shortSha: "abc12345", channel: "REL", filename: "TableA" }),
      fetchExcelContent({ shortSha: "abc12345", channel: "REL", filename: "TableA" }),
    ]);
    expect(calls).toBe(1);
    expect(a1).toBe(a2);
    expect(a1.index.lineCount).toBe(3);

    await fetchExcelContent({ shortSha: "abc12345", channel: "REL", filename: "TableB" });
    await fetchExcelContent({ shortSha: "abc12345", channel: "REL", filename: "TableC" });
    await fetchExcelContent({ shortSha: "abc12345", channel: "REL", filename: "TableD" });

    expect(getCachedExcelContent("abc12345", "REL", "TableA")).toBeNull();
    expect(getCachedExcelContent("abc12345", "REL", "TableD")).not.toBeNull();
    expect(fetchMock).toHaveBeenCalledTimes(4);
  });

  it("fetches and caches per-locale annotations independently and resolves lines in O(1)", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = typeof input === "string" ? input : input.toString();
      const isEn = url.includes("locale=EN");
      return new Response(
        JSON.stringify({
          filename: "AvatarExcelConfigData",
          channel: "REL",
          locale: isEn ? "EN" : "CHS",
          lines: [4, 9],
          keys: ["100", "200"],
          texts: isEn ? { "100": "Furina" } : { "100": "芙宁娜", "200": "水" },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    });

    const chs = await fetchExcelAnnotations({
      shortSha: "abc12345",
      channel: "REL",
      filename: "AvatarExcelConfigData",
      locale: "CHS",
    });
    const en = await fetchExcelAnnotations({
      shortSha: "abc12345",
      channel: "REL",
      filename: "AvatarExcelConfigData",
      locale: "EN",
    });

    expect(lookupAnnotationAtLine(chs, 4)).toEqual({ key: "100", text: "芙宁娜" });
    expect(lookupAnnotationAtLine(chs, 9)).toEqual({ key: "200", text: "水" });
    expect(lookupAnnotationAtLine(chs, 5)).toBeNull();

    expect(lookupAnnotationAtLine(en, 4)).toEqual({ key: "100", text: "Furina" });
    expect(lookupAnnotationAtLine(en, 9)).toEqual({ key: "200", text: null });

    expect(getCachedExcelAnnotations("abc12345", "REL", "AvatarExcelConfigData", "CHS")).toBe(chs);
    expect(getCachedExcelAnnotations("abc12345", "REL", "AvatarExcelConfigData", "EN")).toBe(en);
  });

  it("handles pre-aborted signals, synchronous re-fetch after abort, and mixed signaled/unsignaled waiters", async () => {
    const aborted = new AbortController();
    aborted.abort();
    const fetchSpy = vi.spyOn(globalThis, "fetch");
    await expect(
      fetchExcelContent(
        { shortSha: "abc12345", channel: "REL", filename: "NeverFetched" },
        aborted.signal,
      ),
    ).rejects.toMatchObject({ name: "AbortError" });
    expect(fetchSpy).not.toHaveBeenCalled();

    let callIndex = 0;
    const resolvers: Array<(res: Response) => void> = [];
    fetchSpy.mockImplementation((_input, init) => {
      callIndex += 1;
      const idx = callIndex;
      return new Promise<Response>((resolve, reject) => {
        init?.signal?.addEventListener("abort", () => {
          reject(new DOMException("Aborted", "AbortError"));
        });
        resolvers[idx - 1] = resolve;
      });
    });

    const firstCtrl = new AbortController();
    const firstReq = fetchExcelContent(
      { shortSha: "abc12345", channel: "REL", filename: "RaceTable" },
      firstCtrl.signal,
    );
    firstCtrl.abort();
    const secondCtrl = new AbortController();
    const secondReq = fetchExcelContent(
      { shortSha: "abc12345", channel: "REL", filename: "RaceTable" },
      secondCtrl.signal,
    );

    await expect(firstReq).rejects.toMatchObject({ name: "AbortError" });
    expect(callIndex).toBe(2);
    resolvers[1]?.(new Response('[\n  {"id": 2}\n]', { status: 200 }));
    const resolved = await secondReq;
    expect(resolved.index.lineCount).toBe(3);

    const unsignaled = fetchExcelContent({
      shortSha: "abc12345",
      channel: "REL",
      filename: "SharedTable",
    });
    const signaledCtrl = new AbortController();
    const signaled = fetchExcelContent(
      { shortSha: "abc12345", channel: "REL", filename: "SharedTable" },
      signaledCtrl.signal,
    );
    signaledCtrl.abort();
    await expect(signaled).rejects.toMatchObject({ name: "AbortError" });
    expect(callIndex).toBe(3);
    resolvers[2]?.(new Response('[\n  {"id": 99}\n]', { status: 200 }));
    const shared = await unsignaled;
    expect(shared.index.lineCount).toBe(3);
  });
});
