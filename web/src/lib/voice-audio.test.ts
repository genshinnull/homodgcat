import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { VoiceConfigView } from "@/generated/types";
import { loadMessages } from "@/lib/i18n.svelte.ts";
import type { Locale } from "@/lib/search-url.ts";
import { VoiceAudioController } from "@/lib/voice-audio.svelte.ts";
import * as va from "@/lib/voice-audio.ts";
import { is, rows, same } from "@/test-helpers.ts";

const fail = (m: string): never => {
  throw new Error(m);
};
const mkAudio = () => {
  let src: string | null = null;
  const ev = new Map<string, Set<() => void>>();
  const emit = (t: string) => [...(ev.get(t) ?? [])].forEach((f) => f());
  const a = {
    crossOrigin: null as string | null,
    preload: "",
    currentTime: 0,
    duration: Number.NaN,
    readyState: 0,
    paused: true,
    ended: false,
    loadCalls: 0,
    playHandler: () => ((a.paused = false), (a.ended = false), Promise.resolve()),
    get src() {
      return src ?? "";
    },
    set src(v: string) {
      src = v;
    },
    getAttribute: (n: string) => (n === "src" ? src : null),
    removeAttribute: (n: string) => void (n === "src" && (src = null)),
    load: () => void (a.loadCalls += 1),
    play: () => a.playHandler(),
    pause: () => ((a.paused = true), emit("pause")),
    addEventListener: (t: string, f: () => void) =>
      void (ev.get(t) ?? ev.set(t, new Set()).get(t)!).add(f),
    removeEventListener: (t: string, f: () => void) => void ev.get(t)?.delete(f),
    emit,
  };
  return a;
};
const mkStorage = () => {
  const m = new Map<string, string>();
  const s = {
    throwOnRead: false,
    throwOnWrite: false,
    getItem: (k: string) => (s.throwOnRead ? fail("blocked") : (m.get(k) ?? null)),
    setItem: (k: string, v: string) => (s.throwOnWrite ? fail("quota") : void m.set(k, v)),
    removeItem: (k: string) => void m.delete(k),
  };
  return s;
};

const BASE = "https://storage.homodgcat.wiki/voice";
const CFG0 = { base_url: `${BASE}/`, ext: ".m4a", mime_type: "audio/mp4" };
const CFG: VoiceConfigView = { ...CFG0, languages: ["zh-cn", "en-us"] };
const CHANG = "VO_AQ/VO_NPC/vo_LYAQ001_6_changshun_02a";
const LISA = "VO_Freetalk/VO_Lisa/vo_dialog_MDAQ025_lisa_01";
const [CL, LL] = [CHANG.toLowerCase(), LISA.toLowerCase()];
const B73 = { "zh-cn": "7.3", "en-us": "7.3" };
const AUDIO: va.VoiceAudioMap = {
  [CL]: B73,
  "vo_aq/vo_npc/vo_lyaq001_6_changshun_02b": B73,
  [LL]: { "zh-cn": "7.3" },
  "vo_wq/vo_npc/vo_popcorn _01": { "zh-cn": "7.3-2", "en-us": "7.3" },
  "vo_wq/vo_npc/vo_mu'izz_02": { "en-us": "7.3" },
};
const mkT = (lineKey: string, sourceFile: string) =>
  Object.assign({ lineKey, takeKey: va.voiceTakeKey(lineKey, sourceFile), sourceFile });
const flush = async () => (await Promise.resolve(), await Promise.resolve());

const URL_ROWS = `${BASE}/|.m4a|zh-cn|${CHANG}|7.3|${BASE}/zh-cn/${CL}.m4a?v=7.3;/_voice|.m4a|zh-cn|VO_WQ/VO_NPC/vo_Popcorn _01|7.3-2|/_voice/zh-cn/vo_wq/vo_npc/vo_popcorn%20_01.m4a?v=7.3-2;/_voice/|m4a|en-us|VO_WQ/VO_NPC/vo_Mu'izz_02|7.3|/_voice/en-us/vo_wq/vo_npc/vo_mu'izz_02.m4a?v=7.3;/_voice|.m4a|zh-cn|VO_AQ/vo_hash#1|v 1|/_voice/zh-cn/vo_aq/vo_hash%231.m4a?v=v%201`;
it.each(rows(URL_ROWS))("builds audio URL %#", (row) => {
  const [base_url = "", ext = "", lang = "", stem = "", rev = "", exp = ""] = row.split("|");
  is(va.buildVoiceAudioUrl({ ...CFG, base_url, ext }, lang, stem, rev), exp);
});
const FN_ROWS = `${CHANG}|zh-cn|.m4a|vo_LYAQ001_6_changshun_02a.zh-cn.m4a;VO_WQ/VO_NPC/vo_Popcorn _01|en-us|m4a|vo_Popcorn _01.en-us.m4a;standaloneStem|ja-jp|.m4a|standaloneStem.ja-jp.m4a;|zh-cn|.m4a|voice.zh-cn.m4a`;
it.each(rows(FN_ROWS))("filename #%#", (row) => {
  const [s = "", l = "", e = "", exp = ""] = row.split("|");
  is(va.buildVoiceDownloadFilename(s, l, e), exp);
});

it("resolves languages, defaults, fallbacks, times, and labels", async () => {
  is(va.normalizeVoiceStem("  VO_AQ/VO_NPC/vo_Test_01 "), "vo_aq/vo_npc/vo_test_01");
  is(va.voiceTakeKey("quest:1000#10002102", CHANG), `quest:1000#10002102::${CL}`);
  const rev = va.getVoiceAudioRev;
  same([rev(AUDIO, CHANG, "zh-cn"), rev(AUDIO, LISA, "en-us")], ["7.3", null]);
  same(va.getAvailableLanguagesForRef(CFG, AUDIO, LISA), ["zh-cn"]);
  const avail = va.getAvailableLanguagesForRefs;
  same(avail(CFG, AUDIO, [{ source_file: "VO_BETA/vo_missing_01" }]), []);
  same(avail(null, AUDIO, [{ source_file: CHANG }]), []);
  const defs = [va.defaultVoiceLangForLocale("CHS"), va.defaultVoiceLangForLocale("EN")];
  same(defs, ["zh-cn", "en-us"]);
  const jp: VoiceConfigView = { ...CFG, languages: ["ja-jp", "ko-kr"] };
  const p = va.resolvePreferredVoiceLang;
  const p1 = [p(CFG, "CHS", null), p(CFG, "EN", null), p(CFG, "CHS", "en-us")];
  same(p1, ["zh-cn", "en-us", "en-us"]);
  const p2 = [p(CFG, "CHS", "ja-jp"), p(jp, "CHS", null), p(null, "CHS", null)];
  same(p2, ["zh-cn", "ja-jp", null]);
  const e = va.resolveEffectiveVoiceLang;
  const e1 = [e("en-us", ["zh-cn"]), e("en-us", ["zh-cn", "en-us"]), e("en-us", [])];
  same(e1, ["zh-cn", "en-us", null]);
  const ts = [0, -5, Number.NaN, 2.9, 65.2].map(va.formatVoiceTime);
  is(ts.join(","), "0:00,0:00,0:00,0:02,1:05");
  same([0, Number.NaN, 5.4].map(va.formatVoiceDuration), ["--:--", "--:--", "0:05"]);
  const [enM, zhM] = await Promise.all([loadMessages("en"), loadMessages("zh-Hans")]);
  const [enV, zhV] = [enM.dialogue.voice, zhM.dialogue.voice];
  const lOut = "zh-cn en-us ja-jp ko-kr fr-fr"
    .split(" ")
    .map((l) => va.getVoiceLanguageLabel(l, enV));
  is(lOut.join("|"), "中文|EN|日本語|한국어|fr-fr");
  const nm = va.getVoiceLanguageName;
  const nms = [nm("zh-cn", enV), nm("zh-cn", zhV), nm("fr-fr", zhV)];
  same(nms, ["Chinese voice", "中文配音", "fr-fr"]);
});

describe("VoiceAudioController", () => {
  let storage: ReturnType<typeof mkStorage>;
  let audio: ReturnType<typeof mkAudio>;
  let listeners: Set<(e: StorageEvent) => void>;

  type CfgO = Partial<ConstructorParameters<typeof VoiceAudioController>[0]>;
  const mkCtrl = (o: CfgO = {}) => {
    const b = { getVoiceConfig: () => CFG, getVoiceAudio: () => AUDIO };
    const createAudio = () => audio as unknown as HTMLAudioElement;
    return new VoiceAudioController({ ...b, getLocale: () => "CHS", createAudio, ...o });
  };
  const stubAnchor = () => {
    const a = { href: "", download: "", rel: "", hidden: false, click: vi.fn(), remove: vi.fn() };
    const append = vi.fn();
    vi.stubGlobal("document", { createElement: vi.fn(() => a), body: { append } });
    return { a, append };
  };
  const okBlob = (b = "audio") => {
    const blob = () => Promise.resolve(new Blob([b], { type: "audio/mp4" }));
    return { ok: true, status: 200, blob } as Response;
  };

  beforeEach(() => {
    [storage, audio, listeners] = [mkStorage(), mkAudio(), new Set()];
    type Fn = (e: StorageEvent) => void;
    const addEventListener = (t: string, f: Fn) => void (t === "storage" && listeners.add(f));
    const removeEventListener = (t: string, f: Fn) => void (t === "storage" && listeners.delete(f));
    vi.stubGlobal("window", { localStorage: storage, addEventListener, removeEventListener });
    vi.stubGlobal("document", { createElement: vi.fn(), body: { append: vi.fn() } });
  });
  afterEach(() => (vi.unstubAllGlobals(), vi.restoreAllMocks()));

  it("handles localStorage safely and manages playback, seeking, switching, and language changes", async () => {
    storage.throwOnRead = storage.throwOnWrite = true;
    same([va.readStoredVoiceLang(), va.writeStoredVoiceLang("en-us")], [null, false]);
    storage.throwOnRead = storage.throwOnWrite = false;
    same([va.writeStoredVoiceLang("en-us"), va.readStoredVoiceLang()], [true, "en-us"]);
    storage.removeItem(va.VOICE_LANG_STORAGE_KEY);
    let locale: Locale = "CHS";
    const ctrl = mkCtrl({ getLocale: () => locale });
    const [tA, tB] = [mkT("quest:1000#10002102", CHANG), mkT("quest:308#30801", LISA)];
    is(ctrl.preferredLang, "zh-cn");
    ctrl.togglePlay(tA);
    same(
      [audio.crossOrigin, ctrl.status, ctrl.isLinePlayingOrLoading(tA.lineKey)],
      [null, "loading", true],
    );
    is(audio.src, `${BASE}/zh-cn/${CL}.m4a?v=7.3`);
    await Promise.resolve();
    is(ctrl.status, "playing");
    audio.duration = 5.6;
    audio.emit("loadedmetadata");
    audio.currentTime = 2.1;
    audio.emit("timeupdate");
    same([ctrl.duration, ctrl.currentTime], [5.6, 2.1]);
    ctrl.seek(4.0);
    same([audio.currentTime, ctrl.currentTime], [4.0, 4.0]);
    ctrl.selectLanguage("en-us", tA.lineKey);
    is(storage.getItem(va.VOICE_LANG_STORAGE_KEY), "en-us");
    is(audio.src, `${BASE}/en-us/${CL}.m4a?v=7.3`);
    await Promise.resolve();
    same([ctrl.status, ctrl.activeLang], ["playing", "en-us"]);
    ctrl.togglePlay(tA, "en-us");
    same([ctrl.status, ctrl.isLinePaused(tA.lineKey)], ["paused", true]);
    is(ctrl.isLinePlayingOrLoading(tA.lineKey), false);
    ctrl.togglePlay(tB);
    same([ctrl.activeLineKey, ctrl.activeLang], [tB.lineKey, "zh-cn"]);
    is(audio.src, `${BASE}/zh-cn/${LL}.m4a?v=7.3`);
    await Promise.resolve();
    is(ctrl.status, "playing");
    audio.ended = true;
    audio.emit("ended");
    same([ctrl.status, ctrl.activeLineKey], ["idle", null]);
    locale = "EN";
    is(ctrl.resolveLineLang(tB.lineKey, [{ source_file: LISA }]), "zh-cn");
    ctrl.dispose();
    is(listeners.size, 0);
  });

  it("handles errors, AbortError, no-config no-op, resume without reload, and storage sync", async () => {
    const tA = mkT("quest:1000#10002102", CHANG);
    const dis = mkCtrl({ getVoiceConfig: () => null, getVoiceAudio: () => ({}) });
    dis.togglePlay(tA);
    same([dis.status, await dis.download(tA.takeKey, tA.sourceFile)], ["idle", false]);
    dis.dispose();
    audio.playHandler = () => Promise.reject(new Error("network failed"));
    const ctrl = mkCtrl();
    ctrl.togglePlay(tA);
    await flush();
    same([ctrl.status, ctrl.getTakeStatus(tA.takeKey)], ["error", "error"]);
    audio.playHandler = () => ((audio.paused = false), Promise.resolve());
    ctrl.togglePlay(tA);
    await Promise.resolve();
    is(ctrl.status, "playing");
    const loads = audio.loadCalls;
    audio.readyState = 4;
    audio.duration = 6.0;
    audio.emit("loadedmetadata");
    ctrl.seek(2.5);
    ctrl.selectLanguage("en-us", "quest:1000#999999");
    same([ctrl.activeLang, ctrl.status, ctrl.preferredLang], ["zh-cn", "playing", "en-us"]);
    ctrl.togglePlay(tA, "zh-cn");
    same([ctrl.status, ctrl.currentTime], ["paused", 2.5]);
    ctrl.togglePlay(tA, "zh-cn");
    same([audio.loadCalls, ctrl.status], [loads, "playing"]);
    await Promise.resolve();
    ctrl.togglePlay(tA, "zh-cn");
    is(ctrl.status, "paused");
    ctrl.selectLanguage("en-us", tA.lineKey);
    same([ctrl.status, ctrl.activeTakeKey], ["idle", null]);
    const ev = { key: va.VOICE_LANG_STORAGE_KEY, newValue: "zh-cn" } as StorageEvent;
    for (const f of listeners) f(ev);
    is(ctrl.preferredLang, "zh-cn");
    ctrl.dispose();
    audio.playHandler = () => Promise.reject(new DOMException("aborted", "AbortError"));
    const c2 = mkCtrl();
    c2.togglePlay(tA);
    await flush();
    expect(c2.status).not.toBe("error");
    c2.dispose();
  });

  it("downloads via CORS Blob, revokes object URL, and preserves fetch this-binding", async () => {
    vi.useFakeTimers();
    const { a, append } = stubAnchor();
    const mkU = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:mock-audio");
    const rvU = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(okBlob("audio-bytes"));
    const ctrl = mkCtrl({ createAudio: undefined, fetchImpl: fetchMock, revokeDelayMs: 500 });
    const tk = va.voiceTakeKey("quest:1000#10002102", CHANG);
    is(await ctrl.download(tk, CHANG, "zh-cn"), true);
    const opts = expect.objectContaining({ mode: "cors", credentials: "same-origin" });
    expect(fetchMock).toHaveBeenCalledWith(`${BASE}/zh-cn/${CL}.m4a?v=7.3`, opts);
    same([mkU.mock.calls.length, a.href], [1, "blob:mock-audio"]);
    is(a.download, "vo_LYAQ001_6_changshun_02a.zh-cn.m4a");
    expect(append).toHaveBeenCalledWith(a);
    same([a.click.mock.calls.length, a.remove.mock.calls.length], [1, 1]);
    is(ctrl.getDownloadStatus(tk, "zh-cn"), "idle");
    vi.advanceTimersByTime(500);
    expect(rvU).toHaveBeenCalledWith("blob:mock-audio");
    rvU.mockClear();
    const ctrlDefRevoke = mkCtrl({ createAudio: undefined, fetchImpl: fetchMock });
    is(await ctrlDefRevoke.download(tk, CHANG, "zh-cn"), true);
    vi.advanceTimersByTime(1000);
    expect(rvU).not.toHaveBeenCalled();
    vi.advanceTimersByTime(59_000);
    expect(rvU).toHaveBeenCalledWith("blob:mock-audio");
    ctrlDefRevoke.dispose();
    fetchMock.mockResolvedValueOnce({ ok: false, status: 404 } as Response);
    is(await ctrl.download(tk, CHANG, "en-us"), false);
    is(ctrl.getDownloadStatus(tk, "en-us"), "error");
    ctrl.dispose();
    vi.useRealTimers();
    const mkStrict = (seen: unknown[]) =>
      function (this: unknown, _i: RequestInfo | URL, _o?: RequestInit): Promise<Response> {
        seen.push(this);
        if (this !== undefined && this !== globalThis) throw new TypeError("Illegal invocation");
        return Promise.resolve(okBlob());
      };
    const [seenDef, seenInj]: [unknown[], unknown[]] = [[], []];
    vi.stubGlobal("fetch", mkStrict(seenDef));
    const cDef = mkCtrl({ createAudio: undefined });
    same([await cDef.download(tk, CHANG, "zh-cn"), seenDef], [true, [globalThis]]);
    cDef.dispose();
    const cInj = mkCtrl({ createAudio: undefined, fetchImpl: mkStrict(seenInj) as typeof fetch });
    same([await cInj.download(tk, CHANG, "en-us"), seenInj], [true, [undefined]]);
    cInj.dispose();
  });
});
