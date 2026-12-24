import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { VoiceConfigView } from "@/generated/types";
import { getMessages } from "@/lib/i18n.svelte.ts";
import type { Locale } from "@/lib/search-url.ts";
import { VoiceAudioController } from "@/lib/voice-audio.svelte.ts";
import {
  buildVoiceAudioUrl,
  buildVoiceDownloadFilename,
  defaultVoiceLangForLocale,
  formatVoiceDuration,
  formatVoiceTime,
  getAvailableLanguagesForRef,
  getAvailableLanguagesForRefs,
  getVoiceAudioRev,
  getVoiceLanguageLabel,
  getVoiceLanguageName,
  normalizeVoiceStem,
  readStoredVoiceLang,
  resolveEffectiveVoiceLang,
  resolvePreferredVoiceLang,
  VOICE_LANG_STORAGE_KEY,
  voiceTakeKey,
  writeStoredVoiceLang,
  type VoiceAudioMap,
} from "@/lib/voice-audio.ts";

class FakeAudioElement {
  crossOrigin: string | null = null;
  preload = "";
  currentTime = 0;
  duration = Number.NaN;
  readyState = 0;
  paused = true;
  ended = false;
  #src: string | null = null;
  #listeners = new Map<string, Set<() => void>>();
  loadCalls = 0;
  playHandler: () => Promise<void> = () => {
    this.paused = false;
    this.ended = false;
    return Promise.resolve();
  };

  get src(): string {
    return this.#src ?? "";
  }

  set src(value: string) {
    this.#src = value;
  }

  getAttribute(name: string): string | null {
    return name === "src" ? this.#src : null;
  }

  removeAttribute(name: string): void {
    if (name === "src") {
      this.#src = null;
    }
  }

  load(): void {
    this.loadCalls += 1;
  }

  play(): Promise<void> {
    return this.playHandler();
  }

  pause(): void {
    this.paused = true;
    this.emit("pause");
  }

  addEventListener(type: string, listener: () => void): void {
    const existing = this.#listeners.get(type);
    if (existing !== undefined) {
      existing.add(listener);
    } else {
      this.#listeners.set(type, new Set([listener]));
    }
  }

  removeEventListener(type: string, listener: () => void): void {
    this.#listeners.get(type)?.delete(listener);
  }

  emit(type: string): void {
    for (const listener of [...(this.#listeners.get(type) ?? [])]) {
      listener();
    }
  }
}

class MemoryStorage {
  #map = new Map<string, string>();
  throwOnRead = false;
  throwOnWrite = false;

  getItem(key: string): string | null {
    if (this.throwOnRead) {
      throw new Error("storage blocked");
    }
    return this.#map.get(key) ?? null;
  }

  setItem(key: string, value: string): void {
    if (this.throwOnWrite) {
      throw new Error("storage quota exceeded");
    }
    this.#map.set(key, value);
  }

  removeItem(key: string): void {
    this.#map.delete(key);
  }
}

const SAMPLE_CONFIG: VoiceConfigView = {
  base_url: "https://storage.homodgcat.wiki/voice/",
  ext: ".m4a",
  mime_type: "audio/mp4",
  languages: ["zh-cn", "en-us"],
};

const SAMPLE_AUDIO: VoiceAudioMap = {
  "vo_aq/vo_npc/vo_lyaq001_6_changshun_02a": { "zh-cn": "7.3", "en-us": "7.3" },
  "vo_aq/vo_npc/vo_lyaq001_6_changshun_02b": { "zh-cn": "7.3", "en-us": "7.3" },
  "vo_freetalk/vo_lisa/vo_dialog_mdaq025_lisa_01": { "zh-cn": "7.3" },
  "vo_wq/vo_npc/vo_popcorn _01": { "zh-cn": "7.3-2", "en-us": "7.3" },
  "vo_wq/vo_npc/vo_mu'izz_02": { "en-us": "7.3" },
};

describe("voice-audio utilities", () => {
  it("builds segment-encoded lowercase audio URLs preserving spaces, apostrophes, and revs", () => {
    expect(
      buildVoiceAudioUrl(SAMPLE_CONFIG, "zh-cn", "VO_AQ/VO_NPC/vo_LYAQ001_6_changshun_02a", "7.3"),
    ).toBe(
      "https://storage.homodgcat.wiki/voice/zh-cn/vo_aq/vo_npc/vo_lyaq001_6_changshun_02a.m4a?v=7.3",
    );

    expect(
      buildVoiceAudioUrl(
        { ...SAMPLE_CONFIG, base_url: "/_voice" },
        "zh-cn",
        "VO_WQ/VO_NPC/vo_Popcorn _01",
        "7.3-2",
      ),
    ).toBe("/_voice/zh-cn/vo_wq/vo_npc/vo_popcorn%20_01.m4a?v=7.3-2");

    expect(
      buildVoiceAudioUrl(
        { ...SAMPLE_CONFIG, base_url: "/_voice/", ext: "m4a" },
        "en-us",
        "VO_WQ/VO_NPC/vo_Mu'izz_02",
        "7.3",
      ),
    ).toBe("/_voice/en-us/vo_wq/vo_npc/vo_mu'izz_02.m4a?v=7.3");

    expect(
      buildVoiceAudioUrl(
        { ...SAMPLE_CONFIG, base_url: "/_voice" },
        "zh-cn",
        "VO_AQ/vo_hash#1",
        "v 1",
      ),
    ).toBe("/_voice/zh-cn/vo_aq/vo_hash%231.m4a?v=v%201");
  });

  it("builds readable case-preserving download filenames", () => {
    expect(
      buildVoiceDownloadFilename("VO_AQ/VO_NPC/vo_LYAQ001_6_changshun_02a", "zh-cn", ".m4a"),
    ).toBe("vo_LYAQ001_6_changshun_02a.zh-cn.m4a");
    expect(buildVoiceDownloadFilename("VO_WQ/VO_NPC/vo_Popcorn _01", "en-us", "m4a")).toBe(
      "vo_Popcorn _01.en-us.m4a",
    );
    expect(buildVoiceDownloadFilename("standaloneStem", "ja-jp", ".m4a")).toBe(
      "standaloneStem.ja-jp.m4a",
    );
    expect(buildVoiceDownloadFilename("", "zh-cn", ".m4a")).toBe("voice.zh-cn.m4a");
  });

  it("resolves available languages, preferred defaults, and fallbacks cleanly", () => {
    expect(normalizeVoiceStem("  VO_AQ/VO_NPC/vo_Test_01 ")).toBe("vo_aq/vo_npc/vo_test_01");
    expect(voiceTakeKey("quest:1000#10002102", "VO_AQ/VO_NPC/vo_LYAQ001_6_changshun_02a")).toBe(
      "quest:1000#10002102::vo_aq/vo_npc/vo_lyaq001_6_changshun_02a",
    );

    expect(getVoiceAudioRev(SAMPLE_AUDIO, "VO_AQ/VO_NPC/vo_LYAQ001_6_changshun_02a", "zh-cn")).toBe(
      "7.3",
    );
    expect(
      getVoiceAudioRev(SAMPLE_AUDIO, "VO_Freetalk/VO_Lisa/vo_dialog_MDAQ025_lisa_01", "en-us"),
    ).toBeNull();
    expect(
      getAvailableLanguagesForRef(
        SAMPLE_CONFIG,
        SAMPLE_AUDIO,
        "VO_Freetalk/VO_Lisa/vo_dialog_MDAQ025_lisa_01",
      ),
    ).toEqual(["zh-cn"]);
    expect(
      getAvailableLanguagesForRefs(SAMPLE_CONFIG, SAMPLE_AUDIO, [
        { source_file: "VO_BETA/vo_missing_01" },
      ]),
    ).toEqual([]);
    expect(
      getAvailableLanguagesForRefs(null, SAMPLE_AUDIO, [
        { source_file: "VO_AQ/VO_NPC/vo_LYAQ001_6_changshun_02a" },
      ]),
    ).toEqual([]);

    expect(defaultVoiceLangForLocale("CHS")).toBe("zh-cn");
    expect(defaultVoiceLangForLocale("EN")).toBe("en-us");

    expect(resolvePreferredVoiceLang(SAMPLE_CONFIG, "CHS", null)).toBe("zh-cn");
    expect(resolvePreferredVoiceLang(SAMPLE_CONFIG, "EN", null)).toBe("en-us");
    expect(resolvePreferredVoiceLang(SAMPLE_CONFIG, "CHS", "en-us")).toBe("en-us");
    expect(resolvePreferredVoiceLang(SAMPLE_CONFIG, "CHS", "ja-jp")).toBe("zh-cn");
    expect(
      resolvePreferredVoiceLang({ ...SAMPLE_CONFIG, languages: ["ja-jp", "ko-kr"] }, "CHS", null),
    ).toBe("ja-jp");
    expect(resolvePreferredVoiceLang(null, "CHS", null)).toBeNull();

    expect(resolveEffectiveVoiceLang("en-us", ["zh-cn"])).toBe("zh-cn");
    expect(resolveEffectiveVoiceLang("en-us", ["zh-cn", "en-us"])).toBe("en-us");
    expect(resolveEffectiveVoiceLang("en-us", [])).toBeNull();
  });

  it("formats playback times and language display labels", () => {
    expect(formatVoiceTime(0)).toBe("0:00");
    expect(formatVoiceTime(-5)).toBe("0:00");
    expect(formatVoiceTime(Number.NaN)).toBe("0:00");
    expect(formatVoiceTime(2.9)).toBe("0:02");
    expect(formatVoiceTime(65.2)).toBe("1:05");
    expect(formatVoiceDuration(0)).toBe("--:--");
    expect(formatVoiceDuration(Number.NaN)).toBe("--:--");
    expect(formatVoiceDuration(5.4)).toBe("0:05");

    const enVoice = getMessages("en").dialogue.voice;
    const zhVoice = getMessages("zh-Hans").dialogue.voice;
    expect(getVoiceLanguageLabel("zh-cn", enVoice)).toBe("中文");
    expect(getVoiceLanguageLabel("en-us", enVoice)).toBe("EN");
    expect(getVoiceLanguageLabel("ja-jp", enVoice)).toBe("日本語");
    expect(getVoiceLanguageLabel("ko-kr", enVoice)).toBe("한국어");
    expect(getVoiceLanguageLabel("fr-fr", enVoice)).toBe("fr-fr");
    expect(getVoiceLanguageName("zh-cn", enVoice)).toBe("Chinese voice");
    expect(getVoiceLanguageName("zh-cn", zhVoice)).toBe("中文配音");
    expect(getVoiceLanguageName("fr-fr", zhVoice)).toBe("fr-fr");
  });
});

describe("VoiceAudioController", () => {
  let storage: MemoryStorage;
  let fakeAudio: FakeAudioElement;
  let storageListeners: Set<(event: StorageEvent) => void>;

  beforeEach(() => {
    storage = new MemoryStorage();
    fakeAudio = new FakeAudioElement();
    storageListeners = new Set();

    vi.stubGlobal("window", {
      localStorage: storage,
      addEventListener: (type: string, listener: (event: StorageEvent) => void) => {
        if (type === "storage") {
          storageListeners.add(listener);
        }
      },
      removeEventListener: (type: string, listener: (event: StorageEvent) => void) => {
        if (type === "storage") {
          storageListeners.delete(listener);
        }
      },
    });
    vi.stubGlobal("document", {
      createElement: vi.fn(),
      body: { append: vi.fn() },
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("handles localStorage safely when storage throws or is absent", () => {
    storage.throwOnRead = true;
    storage.throwOnWrite = true;
    expect(readStoredVoiceLang()).toBeNull();
    expect(writeStoredVoiceLang("en-us")).toBe(false);

    storage.throwOnRead = false;
    storage.throwOnWrite = false;
    expect(writeStoredVoiceLang("en-us")).toBe(true);
    expect(readStoredVoiceLang()).toBe("en-us");
  });

  it("manages single-element playback, seeking, switching lines, and language switches", async () => {
    let locale: Locale = "CHS";
    const controller = new VoiceAudioController({
      getVoiceConfig: () => SAMPLE_CONFIG,
      getVoiceAudio: () => SAMPLE_AUDIO,
      getLocale: () => locale,
      createAudio: () => fakeAudio as unknown as HTMLAudioElement,
    });

    const targetA = {
      lineKey: "quest:1000#10002102",
      takeKey: voiceTakeKey("quest:1000#10002102", "VO_AQ/VO_NPC/vo_LYAQ001_6_changshun_02a"),
      sourceFile: "VO_AQ/VO_NPC/vo_LYAQ001_6_changshun_02a",
    };
    const targetB = {
      lineKey: "quest:308#30801",
      takeKey: voiceTakeKey("quest:308#30801", "VO_Freetalk/VO_Lisa/vo_dialog_MDAQ025_lisa_01"),
      sourceFile: "VO_Freetalk/VO_Lisa/vo_dialog_MDAQ025_lisa_01",
    };

    expect(controller.preferredLang).toBe("zh-cn");
    controller.togglePlay(targetA);
    expect(fakeAudio.crossOrigin).toBe("anonymous");
    expect(fakeAudio.src).toBe(
      "https://storage.homodgcat.wiki/voice/zh-cn/vo_aq/vo_npc/vo_lyaq001_6_changshun_02a.m4a?v=7.3",
    );
    expect(controller.status).toBe("loading");
    expect(controller.isLinePlayingOrLoading(targetA.lineKey)).toBe(true);

    await Promise.resolve();
    expect(controller.status).toBe("playing");

    fakeAudio.duration = 5.6;
    fakeAudio.emit("loadedmetadata");
    expect(controller.duration).toBe(5.6);

    fakeAudio.currentTime = 2.1;
    fakeAudio.emit("timeupdate");
    expect(controller.currentTime).toBe(2.1);

    controller.seek(4.0);
    expect(fakeAudio.currentTime).toBe(4.0);
    expect(controller.currentTime).toBe(4.0);

    controller.selectLanguage("en-us", targetA.lineKey);
    expect(storage.getItem(VOICE_LANG_STORAGE_KEY)).toBe("en-us");
    expect(fakeAudio.src).toBe(
      "https://storage.homodgcat.wiki/voice/en-us/vo_aq/vo_npc/vo_lyaq001_6_changshun_02a.m4a?v=7.3",
    );
    await Promise.resolve();
    expect(controller.status).toBe("playing");
    expect(controller.activeLang).toBe("en-us");

    controller.togglePlay(targetA, "en-us");
    expect(controller.status).toBe("paused");
    expect(controller.isLinePaused(targetA.lineKey)).toBe(true);
    expect(controller.isLinePlayingOrLoading(targetA.lineKey)).toBe(false);

    controller.togglePlay(targetB);
    expect(controller.activeLineKey).toBe(targetB.lineKey);
    expect(controller.activeLang).toBe("zh-cn");
    expect(fakeAudio.src).toBe(
      "https://storage.homodgcat.wiki/voice/zh-cn/vo_freetalk/vo_lisa/vo_dialog_mdaq025_lisa_01.m4a?v=7.3",
    );
    await Promise.resolve();
    expect(controller.status).toBe("playing");

    fakeAudio.ended = true;
    fakeAudio.emit("ended");
    expect(controller.status).toBe("idle");
    expect(controller.activeLineKey).toBeNull();

    locale = "EN";
    expect(
      controller.resolveLineLang(targetB.lineKey, [
        { source_file: "VO_Freetalk/VO_Lisa/vo_dialog_MDAQ025_lisa_01" },
      ]),
    ).toBe("zh-cn");

    controller.dispose();
    expect(storageListeners.size).toBe(0);
  });

  it("sets error state on playback failure and recovers on retry", async () => {
    fakeAudio.playHandler = () => Promise.reject(new Error("network failed"));
    const controller = new VoiceAudioController({
      getVoiceConfig: () => SAMPLE_CONFIG,
      getVoiceAudio: () => SAMPLE_AUDIO,
      getLocale: () => "CHS",
      createAudio: () => fakeAudio as unknown as HTMLAudioElement,
    });

    const target = {
      lineKey: "quest:1000#10002102",
      takeKey: voiceTakeKey("quest:1000#10002102", "VO_AQ/VO_NPC/vo_LYAQ001_6_changshun_02a"),
      sourceFile: "VO_AQ/VO_NPC/vo_LYAQ001_6_changshun_02a",
    };

    controller.togglePlay(target);
    await Promise.resolve();
    await Promise.resolve();
    expect(controller.status).toBe("error");
    expect(controller.getTakeStatus(target.takeKey)).toBe("error");

    fakeAudio.playHandler = () => {
      fakeAudio.paused = false;
      return Promise.resolve();
    };
    controller.togglePlay(target);
    await Promise.resolve();
    expect(controller.status).toBe("playing");

    controller.dispose();
  });

  it("downloads via CORS fetch Blob with case-preserving filename and revokes object URL", async () => {
    vi.useFakeTimers();
    const clickSpy = vi.fn();
    const removeSpy = vi.fn();
    const appendSpy = vi.fn();
    const fakeAnchor = {
      href: "",
      download: "",
      rel: "",
      hidden: false,
      click: clickSpy,
      remove: removeSpy,
    };
    vi.stubGlobal("document", {
      createElement: vi.fn(() => fakeAnchor),
      body: { append: appendSpy },
    });
    const createObjectURL = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:mock-audio");
    const revokeObjectURL = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});

    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue({
      ok: true,
      status: 200,
      blob: () => Promise.resolve(new Blob(["audio-bytes"], { type: "audio/mp4" })),
    } as Response);

    const controller = new VoiceAudioController({
      getVoiceConfig: () => SAMPLE_CONFIG,
      getVoiceAudio: () => SAMPLE_AUDIO,
      getLocale: () => "CHS",
      fetchImpl: fetchMock,
      revokeDelayMs: 500,
    });

    const takeKey = voiceTakeKey("quest:1000#10002102", "VO_AQ/VO_NPC/vo_LYAQ001_6_changshun_02a");
    const ok = await controller.download(
      takeKey,
      "VO_AQ/VO_NPC/vo_LYAQ001_6_changshun_02a",
      "zh-cn",
    );

    expect(ok).toBe(true);
    expect(fetchMock).toHaveBeenCalledWith(
      "https://storage.homodgcat.wiki/voice/zh-cn/vo_aq/vo_npc/vo_lyaq001_6_changshun_02a.m4a?v=7.3",
      expect.objectContaining({ mode: "cors", credentials: "same-origin" }),
    );
    expect(createObjectURL).toHaveBeenCalledTimes(1);
    expect(fakeAnchor.href).toBe("blob:mock-audio");
    expect(fakeAnchor.download).toBe("vo_LYAQ001_6_changshun_02a.zh-cn.m4a");
    expect(appendSpy).toHaveBeenCalledWith(fakeAnchor);
    expect(clickSpy).toHaveBeenCalledTimes(1);
    expect(removeSpy).toHaveBeenCalledTimes(1);
    expect(controller.getDownloadStatus(takeKey, "zh-cn")).toBe("idle");

    vi.advanceTimersByTime(500);
    expect(revokeObjectURL).toHaveBeenCalledWith("blob:mock-audio");

    fetchMock.mockResolvedValueOnce({
      ok: false,
      status: 404,
    } as Response);
    const failed = await controller.download(
      takeKey,
      "VO_AQ/VO_NPC/vo_LYAQ001_6_changshun_02a",
      "en-us",
    );
    expect(failed).toBe(false);
    expect(controller.getDownloadStatus(takeKey, "en-us")).toBe("error");

    controller.dispose();
    vi.useRealTimers();
  });

  it("invokes default and injected fetch without binding controller as this", async () => {
    const fakeAnchor = {
      href: "",
      download: "",
      rel: "",
      hidden: false,
      click: vi.fn(),
      remove: vi.fn(),
    };
    vi.stubGlobal("document", {
      createElement: vi.fn(() => fakeAnchor),
      body: { append: vi.fn() },
    });
    vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:mock-bound-check");
    vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});

    const seenDefaultThis: unknown[] = [];
    const strictGlobalFetch = function (
      this: unknown,
      _input: RequestInfo | URL,
      _init?: RequestInit,
    ): Promise<Response> {
      seenDefaultThis.push(this);
      if (this !== undefined && this !== globalThis) {
        throw new TypeError("Failed to execute 'fetch' on 'Window': Illegal invocation");
      }
      return Promise.resolve({
        ok: true,
        status: 200,
        blob: () => Promise.resolve(new Blob(["audio"], { type: "audio/mp4" })),
      } as Response);
    };
    vi.stubGlobal("fetch", strictGlobalFetch);

    const defaultController = new VoiceAudioController({
      getVoiceConfig: () => SAMPLE_CONFIG,
      getVoiceAudio: () => SAMPLE_AUDIO,
      getLocale: () => "CHS",
    });
    const takeKey = voiceTakeKey("quest:1000#10002102", "VO_AQ/VO_NPC/vo_LYAQ001_6_changshun_02a");
    expect(
      await defaultController.download(takeKey, "VO_AQ/VO_NPC/vo_LYAQ001_6_changshun_02a", "zh-cn"),
    ).toBe(true);
    expect(seenDefaultThis).toEqual([globalThis]);
    defaultController.dispose();

    const seenInjectedThis: unknown[] = [];
    const strictInjectedFetch = function (
      this: unknown,
      _input: RequestInfo | URL,
      _init?: RequestInit,
    ): Promise<Response> {
      seenInjectedThis.push(this);
      if (this !== undefined && this !== globalThis) {
        throw new TypeError("Failed to execute 'fetch' on 'Window': Illegal invocation");
      }
      return Promise.resolve({
        ok: true,
        status: 200,
        blob: () => Promise.resolve(new Blob(["audio"], { type: "audio/mp4" })),
      } as Response);
    };

    const injectedController = new VoiceAudioController({
      getVoiceConfig: () => SAMPLE_CONFIG,
      getVoiceAudio: () => SAMPLE_AUDIO,
      getLocale: () => "CHS",
      fetchImpl: strictInjectedFetch as typeof fetch,
    });
    expect(
      await injectedController.download(
        takeKey,
        "VO_AQ/VO_NPC/vo_LYAQ001_6_changshun_02a",
        "en-us",
      ),
    ).toBe(true);
    expect(seenInjectedThis).toEqual([undefined]);
    injectedController.dispose();
  });

  it("resumes paused takes without reloading, isolates other-line language switches, and cleans up on dispose", async () => {
    const controller = new VoiceAudioController({
      getVoiceConfig: () => SAMPLE_CONFIG,
      getVoiceAudio: () => SAMPLE_AUDIO,
      getLocale: () => "CHS",
      createAudio: () => fakeAudio as unknown as HTMLAudioElement,
    });

    const targetA = {
      lineKey: "quest:1000#10002102",
      takeKey: voiceTakeKey("quest:1000#10002102", "VO_AQ/VO_NPC/vo_LYAQ001_6_changshun_02a"),
      sourceFile: "VO_AQ/VO_NPC/vo_LYAQ001_6_changshun_02a",
    };

    controller.togglePlay(targetA);
    await Promise.resolve();
    const loadsAfterStart = fakeAudio.loadCalls;
    fakeAudio.readyState = 4;
    fakeAudio.duration = 6.0;
    fakeAudio.emit("loadedmetadata");
    controller.seek(2.5);

    controller.selectLanguage("en-us", "quest:1000#999999");
    expect(controller.activeLang).toBe("zh-cn");
    expect(controller.status).toBe("playing");
    expect(controller.preferredLang).toBe("en-us");

    controller.togglePlay(targetA, "zh-cn");
    expect(controller.status).toBe("paused");
    expect(controller.currentTime).toBe(2.5);

    controller.togglePlay(targetA, "zh-cn");
    expect(fakeAudio.loadCalls).toBe(loadsAfterStart);
    expect(controller.status).toBe("playing");
    await Promise.resolve();

    controller.togglePlay(targetA, "zh-cn");
    expect(controller.status).toBe("paused");
    controller.selectLanguage("en-us", targetA.lineKey);
    expect(controller.status).toBe("idle");
    expect(controller.activeTakeKey).toBeNull();

    for (const listener of storageListeners) {
      listener({ key: VOICE_LANG_STORAGE_KEY, newValue: "zh-cn" } as StorageEvent);
    }
    expect(controller.preferredLang).toBe("zh-cn");

    controller.dispose();
  });

  it("ignores rapid-switch AbortError and safely no-ops when voiceConfig is absent", async () => {
    const disabledController = new VoiceAudioController({
      getVoiceConfig: () => null,
      getVoiceAudio: () => ({}),
      getLocale: () => "CHS",
      createAudio: () => fakeAudio as unknown as HTMLAudioElement,
    });
    const target = {
      lineKey: "quest:1000#10002102",
      takeKey: voiceTakeKey("quest:1000#10002102", "VO_AQ/VO_NPC/vo_LYAQ001_6_changshun_02a"),
      sourceFile: "VO_AQ/VO_NPC/vo_LYAQ001_6_changshun_02a",
    };
    disabledController.togglePlay(target);
    expect(disabledController.status).toBe("idle");
    expect(await disabledController.download(target.takeKey, target.sourceFile)).toBe(false);
    disabledController.dispose();

    fakeAudio.playHandler = () => Promise.reject(new DOMException("aborted", "AbortError"));
    const controller = new VoiceAudioController({
      getVoiceConfig: () => SAMPLE_CONFIG,
      getVoiceAudio: () => SAMPLE_AUDIO,
      getLocale: () => "CHS",
      createAudio: () => fakeAudio as unknown as HTMLAudioElement,
    });
    controller.togglePlay(target);
    await Promise.resolve();
    await Promise.resolve();
    expect(controller.status).not.toBe("error");
    controller.dispose();
  });
});
