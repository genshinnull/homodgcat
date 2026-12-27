import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { VoiceConfigView } from "@/generated/types";
import { VoiceAudioController } from "@/lib/voice-audio.svelte.ts";
import * as va from "@/lib/voice-audio.ts";
import { is, rows, same } from "@/test-helpers.ts";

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

const BASE = "https://storage.homodgcat.wiki/voice";
const CFG0 = { base_url: `${BASE}/`, ext: ".m4a", mime_type: "audio/mp4" };
const CFG: VoiceConfigView = { ...CFG0, languages: ["zh-cn", "en-us"] };
const CHANG = "VO_AQ/VO_NPC/vo_LYAQ001_6_changshun_02a";
const CHANG_B = "VO_AQ/VO_NPC/vo_LYAQ001_6_changshun_02b";
const LISA = "VO_Freetalk/VO_Lisa/vo_dialog_MDAQ025_lisa_01";
const [CL, LL] = [CHANG.toLowerCase(), LISA.toLowerCase()];
const B73 = { "zh-cn": "7.3", "en-us": "7.3" };
const AUDIO: va.VoiceAudioMap = {
  [CL]: B73,
  [CHANG_B.toLowerCase()]: B73,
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

it("resolves strict display-locale voice availability, twin refs, and time formatting", () => {
  is(va.normalizeVoiceStem("  VO_AQ/VO_NPC/vo_Test_01 "), "vo_aq/vo_npc/vo_test_01");
  is(va.voiceTakeKey("quest:1000#10002102", CHANG), `quest:1000#10002102::${CL}`);
  same([va.voiceLangForLocale("CHS"), va.voiceLangForLocale("EN")], ["zh-cn", "en-us"]);
  const zhOnly: VoiceConfigView = { ...CFG, languages: ["zh-cn"] };
  same(
    [
      va.resolveVoiceLangForLocale(CFG, "CHS"),
      va.resolveVoiceLangForLocale(CFG, "EN"),
      va.resolveVoiceLangForLocale(zhOnly, "EN"),
      va.resolveVoiceLangForLocale(null, "CHS"),
    ],
    ["zh-cn", "en-us", null, null],
  );
  same(
    [va.getVoiceAudioRev(AUDIO, CHANG, "zh-cn"), va.getVoiceAudioRev(AUDIO, LISA, "en-us")],
    ["7.3", null],
  );
  same(
    [
      va.hasVoiceAudioForRef(CFG, AUDIO, LISA, "CHS"),
      va.hasVoiceAudioForRef(CFG, AUDIO, LISA, "EN"),
      va.hasVoiceAudioForRef(zhOnly, AUDIO, CHANG, "EN"),
      va.hasVoiceAudioForRefs(CFG, AUDIO, [{ source_file: "VO_BETA/vo_missing_01" }], "CHS"),
      va.hasVoiceAudioForRefs(null, AUDIO, [{ source_file: CHANG }], "CHS"),
    ],
    [true, false, false, false, false],
  );
  same(
    [
      va.isGenderedTwinRefs([
        { source_file: "a", gender: 2 },
        { source_file: "b", gender: 1 },
      ]),
      va.isGenderedTwinRefs([
        { source_file: "b", gender: 1 },
        { source_file: "a", gender: 2 },
      ]),
      va.isGenderedTwinRefs([
        { source_file: "a", gender: 2 },
        { source_file: "b", gender: 2 },
      ]),
      va.isGenderedTwinRefs([
        { source_file: "a", gender: 2 },
        { source_file: "b", gender: 1 },
        { source_file: "c", gender: 0 },
      ]),
      va.isGenderedTwinRefs([
        { source_file: "a", gender: 0 },
        { source_file: "b", gender: 0 },
      ]),
      va.isGenderedTwinRefs([{ source_file: "a", gender: 2 }]),
    ],
    [true, true, false, false, false, false],
  );
  const ts = [0, -5, Number.NaN, 2.9, 65.2].map(va.formatVoiceTime);
  is(ts.join(","), "0:00,0:00,0:00,0:02,1:05");
  same([0, Number.NaN, 5.4].map(va.formatVoiceDuration), ["--:--", "--:--", "0:05"]);
});

describe("VoiceAudioController", () => {
  let audio: ReturnType<typeof mkAudio>;

  type CfgO = Partial<ConstructorParameters<typeof VoiceAudioController>[0]>;
  const mkCtrl = (o: CfgO = {}) => {
    const b = { getVoiceConfig: () => CFG, getVoiceAudio: () => AUDIO };
    const createAudio = () => audio as unknown as HTMLAudioElement;
    return new VoiceAudioController({ ...b, createAudio, ...o });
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
    audio = mkAudio();
    vi.stubGlobal("document", { createElement: vi.fn(), body: { append: vi.fn() } });
  });
  afterEach(() => (vi.unstubAllGlobals(), vi.restoreAllMocks()));

  it("manages strict-locale playback, bilingual & twin switching, seeking, and stopIfLocaleNot", async () => {
    const ctrl = mkCtrl();
    const lk = "quest:1000#10002102";
    const [tA, tA2, tB] = [mkT(lk, CHANG), mkT(lk, CHANG_B), mkT("quest:308#30801", LISA)];
    ctrl.togglePlay(tB, "EN");
    same([ctrl.status, ctrl.activeLocale, ctrl.activeLineKey], ["idle", null, null]);
    ctrl.togglePlay(tA, "CHS");
    same(
      [
        audio.crossOrigin,
        ctrl.status,
        ctrl.activeLocale,
        ctrl.isLinePlayingOrLoading(lk),
        ctrl.isLinePlayingOrLoading(lk, "CHS"),
        ctrl.isLinePlayingOrLoading(lk, "EN"),
        ctrl.isTakePlayingOrLoading(tA.takeKey, "CHS"),
        ctrl.isTakePlayingOrLoading(tA.takeKey, "EN"),
        ctrl.isTakeActive(tA.takeKey, "CHS"),
        ctrl.isTakeActive(tA.takeKey, "EN"),
      ],
      [null, "loading", "CHS", true, true, false, true, false, true, false],
    );
    is(audio.src, `${BASE}/zh-cn/${CL}.m4a?v=7.3`);
    await Promise.resolve();
    is(ctrl.status, "playing");
    ctrl.togglePlay(tA2, "CHS");
    await Promise.resolve();
    same(
      [
        ctrl.isLinePlayingOrLoading(lk, "CHS"),
        ctrl.isTakePlayingOrLoading(tA.takeKey, "CHS"),
        ctrl.isTakePlayingOrLoading(tA2.takeKey, "CHS"),
        ctrl.isTakeActive(tA.takeKey, "CHS"),
        ctrl.isTakeActive(tA2.takeKey, "CHS"),
      ],
      [true, false, true, false, true],
    );
    audio.duration = 5.6;
    audio.emit("loadedmetadata");
    audio.currentTime = 2.1;
    audio.emit("timeupdate");
    same([ctrl.duration, ctrl.currentTime], [5.6, 2.1]);
    ctrl.seek(4.0);
    same([audio.currentTime, ctrl.currentTime], [4.0, 4.0]);
    ctrl.togglePlay(tA, "EN");
    is(audio.src, `${BASE}/en-us/${CL}.m4a?v=7.3`);
    await Promise.resolve();
    same([ctrl.status, ctrl.activeLocale], ["playing", "EN"]);
    same(
      [ctrl.getTakeStatus(tA.takeKey, "EN"), ctrl.getTakeStatus(tA.takeKey, "CHS")],
      ["playing", "idle"],
    );
    ctrl.stopIfLocaleNot(["CHS", "EN"]);
    is(ctrl.status, "playing");
    ctrl.stopIfLocaleNot(["CHS"]);
    same([ctrl.status, ctrl.activeLocale, ctrl.activeTakeKey], ["idle", null, null]);
    ctrl.togglePlay(tA, "EN");
    await Promise.resolve();
    ctrl.togglePlay(tA, "EN");
    same(
      [ctrl.status, ctrl.isLinePaused(lk, "EN"), ctrl.isLinePaused(lk, "CHS")],
      ["paused", true, false],
    );
    ctrl.stopIfLocaleNot(["CHS"]);
    same([ctrl.status, ctrl.activeLocale], ["idle", null]);
    ctrl.togglePlay(tB, "CHS");
    same([ctrl.activeLineKey, ctrl.activeLocale], [tB.lineKey, "CHS"]);
    is(audio.src, `${BASE}/zh-cn/${LL}.m4a?v=7.3`);
    await Promise.resolve();
    is(ctrl.status, "playing");
    audio.ended = true;
    audio.emit("ended");
    same([ctrl.status, ctrl.activeLineKey, ctrl.activeLocale], ["idle", null, null]);
    ctrl.dispose();
  });

  it("handles pause while loading, stale pause event, errors, AbortError, and resume without reload", async () => {
    const tA = mkT("quest:1000#10002102", CHANG);
    const tSameStem = mkT("quest:1000#10002103", CHANG);
    const dis = mkCtrl({ getVoiceConfig: () => null, getVoiceAudio: () => ({}) });
    dis.togglePlay(tA, "CHS");
    same([dis.status, await dis.download(tA.takeKey, tA.sourceFile, "CHS")], ["idle", false]);
    dis.dispose();
    let resolvePending: (() => void) | null = null;
    audio.playHandler = () =>
      new Promise<void>((res) => {
        resolvePending = () => ((audio.paused = false), res());
      });
    const ctrl = mkCtrl();
    ctrl.togglePlay(tA, "CHS");
    is(ctrl.status, "loading");
    ctrl.pause();
    is(ctrl.status, "paused");
    resolvePending!();
    await flush();
    is(ctrl.status, "paused");
    audio.playHandler = () => ((audio.paused = false), Promise.resolve());
    audio.readyState = 4;
    ctrl.togglePlay(tA, "CHS");
    await Promise.resolve();
    is(ctrl.status, "playing");
    ctrl.togglePlay(tSameStem, "CHS");
    await Promise.resolve();
    audio.emit("pause");
    is(ctrl.status, "playing");
    ctrl.stop();
    audio.playHandler = () => Promise.reject(new Error("network failed"));
    ctrl.togglePlay(tA, "CHS");
    await flush();
    same(
      [
        ctrl.status,
        ctrl.getTakeStatus(tA.takeKey, "CHS"),
        ctrl.isLineError(tA.lineKey, "CHS"),
        ctrl.isLineError(tA.lineKey, "EN"),
      ],
      ["error", "error", true, false],
    );
    ctrl.stopIfLocaleNot(["EN"]);
    same([ctrl.status, ctrl.activeLocale], ["idle", null]);
    audio.playHandler = () => ((audio.paused = false), Promise.resolve());
    ctrl.togglePlay(tA, "CHS");
    await Promise.resolve();
    is(ctrl.status, "playing");
    const loads = audio.loadCalls;
    audio.readyState = 4;
    audio.duration = 6.0;
    audio.emit("loadedmetadata");
    ctrl.seek(2.5);
    ctrl.togglePlay(tA, "CHS");
    same([ctrl.status, ctrl.currentTime], ["paused", 2.5]);
    ctrl.togglePlay(tA, "CHS");
    same([audio.loadCalls, ctrl.status], [loads, "playing"]);
    await Promise.resolve();
    ctrl.dispose();
    audio.playHandler = () => Promise.reject(new DOMException("aborted", "AbortError"));
    const c2 = mkCtrl();
    c2.togglePlay(tA, "CHS");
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
    is(await ctrl.download(tk, CHANG, "CHS"), true);
    const opts = expect.objectContaining({ mode: "cors", credentials: "same-origin" });
    expect(fetchMock).toHaveBeenCalledWith(`${BASE}/zh-cn/${CL}.m4a?v=7.3`, opts);
    same([mkU.mock.calls.length, a.href], [1, "blob:mock-audio"]);
    is(a.download, "vo_LYAQ001_6_changshun_02a.zh-cn.m4a");
    expect(append).toHaveBeenCalledWith(a);
    same([a.click.mock.calls.length, a.remove.mock.calls.length], [1, 1]);
    is(ctrl.getDownloadStatus(tk, "CHS"), "idle");
    vi.advanceTimersByTime(500);
    expect(rvU).toHaveBeenCalledWith("blob:mock-audio");
    rvU.mockClear();
    const ctrlDefRevoke = mkCtrl({ createAudio: undefined, fetchImpl: fetchMock });
    is(await ctrlDefRevoke.download(tk, CHANG, "CHS"), true);
    vi.advanceTimersByTime(1000);
    expect(rvU).not.toHaveBeenCalled();
    vi.advanceTimersByTime(59_000);
    expect(rvU).toHaveBeenCalledWith("blob:mock-audio");
    ctrlDefRevoke.dispose();
    is(await ctrl.download(va.voiceTakeKey("quest:308#30801", LISA), LISA, "EN"), false);
    fetchMock.mockResolvedValueOnce({ ok: false, status: 404 } as Response);
    is(await ctrl.download(tk, CHANG, "EN"), false);
    is(ctrl.getDownloadStatus(tk, "EN"), "error");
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
    same([await cDef.download(tk, CHANG, "CHS"), seenDef], [true, [globalThis]]);
    cDef.dispose();
    const cInj = mkCtrl({ createAudio: undefined, fetchImpl: mkStrict(seenInj) as typeof fetch });
    same([await cInj.download(tk, CHANG, "EN"), seenInj], [true, [undefined]]);
    cInj.dispose();
  });
});
