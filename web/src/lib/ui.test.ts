import { afterEach, describe, expect, it, vi } from "vitest";

import { ChunkedListController, DebouncedValue, yieldToMain } from "@/lib/ui.svelte.ts";
import { is } from "@/test-helpers.ts";

describe("ui performance helpers", () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("yieldToMain uses scheduler.yield when available and falls back to setTimeout", async () => {
    const spy = vi.fn(() => Promise.resolve());
    vi.stubGlobal("scheduler", { yield: spy });
    await yieldToMain();
    expect(spy).toHaveBeenCalledTimes(1);

    vi.stubGlobal("scheduler", undefined);
    vi.useFakeTimers();
    let done = false;
    const p = yieldToMain().then(() => {
      done = true;
    });
    is(done, false);
    vi.runAllTimers();
    await p;
    is(done, true);
  });

  it("DebouncedValue debounces updates and flushes immediately", () => {
    vi.useFakeTimers();
    const d = new DebouncedValue("", 120);
    is(d.value, "");
    d.set("a");
    vi.advanceTimersByTime(80);
    is(d.value, "");
    d.set("ab");
    vi.advanceTimersByTime(80);
    is(d.value, "");
    vi.advanceTimersByTime(40);
    is(d.value, "ab");
    d.set("abc");
    d.flush("");
    is(d.value, "");
    vi.advanceTimersByTime(200);
    is(d.value, "");
    d.dispose();
  });

  it("ChunkedListController mounts first batch immediately, streams remaining, and cancels on change", async () => {
    vi.stubGlobal("scheduler", { yield: () => Promise.resolve() });
    const frames: FrameRequestCallback[] = [];
    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
      frames.push(cb);
      return frames.length;
    });
    vi.stubGlobal("cancelAnimationFrame", () => {});

    const ctrl = new ChunkedListController(80, 80);
    const items = Array.from({ length: 200 }, (_, i) => i);
    ctrl.sync(items.length, "k1");
    is(ctrl.limit, 80);
    is(ctrl.slice(items).length, 80);
    is(ctrl.streaming, true);

    frames.shift()?.(16);
    await Promise.resolve();
    await Promise.resolve();
    is(ctrl.limit, 160);
    is(ctrl.streaming, true);

    ctrl.sync(30, "k2");
    is(ctrl.limit, 30);
    is(ctrl.streaming, false);

    while (frames.length) frames.shift()?.(32);
    await Promise.resolve();
    await Promise.resolve();
    is(ctrl.limit, 30);

    ctrl.sync(200, "k3");
    is(ctrl.limit, 80);
    for (let i = 0; i < 3; i += 1) {
      frames.shift()?.(16 * (i + 1));
      await Promise.resolve();
      await Promise.resolve();
    }
    is(ctrl.limit, 200);
    is(ctrl.streaming, false);
    ctrl.dispose();
  });
});
