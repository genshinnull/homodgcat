import type { VoiceConfigView } from "@/generated/types";
import type { Locale } from "@/lib/search-url.ts";
import { clamp } from "@/lib/utils.ts";
import * as va from "@/lib/voice-audio.ts";

type Target = Readonly<{ lineKey: string; takeKey: string; sourceFile: string }>;
type Options = Readonly<{
  getVoiceConfig: () => VoiceConfigView | null | undefined;
  getVoiceAudio: () => va.VoiceAudioMap | null | undefined;
  createAudio?: () => HTMLAudioElement;
  fetchImpl?: typeof fetch;
  revokeDelayMs?: number;
}>;
const posDur = (a: HTMLAudioElement) =>
  Number.isFinite(a.duration) && a.duration > 0 ? a.duration : 0;
const drain = <T>(dict: Record<string, T>, fn: (v: T, k: string) => void) => {
  for (const k of Object.keys(dict)) {
    fn(dict[k]!, k);
    delete dict[k];
  }
};

export class VoiceAudioController {
  readonly #opts: Options;
  #target = $state.raw<Target | null>(null);
  activeLineKey = $derived(this.#target?.lineKey ?? null);
  activeTakeKey = $derived(this.#target?.takeKey ?? null);
  activeLocale = $state<Locale | null>(null);
  status = $state<va.VoicePlaybackStatus>("idle");
  currentTime = $state(0);
  duration = $state(0);
  #downloads = $state.raw<Readonly<Record<string, va.VoiceDownloadStatus>>>({});
  #audio: HTMLAudioElement | null = null;
  #cleanups: (() => void)[] = [];
  #dlAborts: Record<string, AbortController> = Object.create(null);
  #revokeTimers: Record<string, ReturnType<typeof setTimeout>> = Object.create(null);
  #playSeq = 0;
  #disposed = false;

  constructor(options: Options) {
    this.#opts = options;
  }
  #isLive = () => this.status === "playing" || this.status === "loading";
  #matchesLine = (lineKey: string, locale?: Locale) =>
    this.#target?.lineKey === lineKey && (locale === undefined || this.activeLocale === locale);
  #matchesTake = (takeKey: string, locale?: Locale) =>
    this.#target?.takeKey === takeKey && (locale === undefined || this.activeLocale === locale);
  isLinePlayingOrLoading = (lineKey: string, locale?: Locale) =>
    this.#matchesLine(lineKey, locale) && this.#isLive();
  isLinePaused = (lineKey: string, locale?: Locale) =>
    this.#matchesLine(lineKey, locale) && this.status === "paused";
  isLineError = (lineKey: string, locale?: Locale) =>
    this.#matchesLine(lineKey, locale) && this.status === "error";
  isTakePlayingOrLoading = (takeKey: string, locale: Locale) =>
    this.#matchesTake(takeKey, locale) && this.#isLive();
  isTakeActive = (takeKey: string, locale?: Locale) =>
    this.#matchesTake(takeKey, locale) && this.status !== "idle";
  getTakeStatus = (takeKey: string, locale: Locale): va.VoicePlaybackStatus =>
    this.#matchesTake(takeKey, locale) ? this.status : "idle";
  getDownloadStatus = (takeKey: string, locale: Locale): va.VoiceDownloadStatus =>
    this.#downloads[`${takeKey}::${locale}`] ?? "idle";

  #resolve(src: string, locale: Locale) {
    const [cfg, map] = [this.#opts.getVoiceConfig(), this.#opts.getVoiceAudio()];
    const lang = va.resolveVoiceLangForLocale(cfg, locale);
    const rev = lang ? va.getVoiceAudioRev(map, src, lang) : null;
    if (!cfg || !lang || !rev) return null;
    const url = va.buildVoiceAudioUrl(cfg, lang, src, rev);
    return { locale, lang, url, filename: va.buildVoiceDownloadFilename(src, lang, cfg.ext) };
  }
  #markPlaying = (a: HTMLAudioElement, syncDur: boolean) => {
    this.status = "playing";
    if (syncDur) this.duration = posDur(a) || this.duration;
  };
  #ensureAudio(): HTMLAudioElement | null {
    if (this.#disposed || (!this.#opts.createAudio && typeof Audio === "undefined")) return null;
    if (this.#audio) return this.#audio;
    const a = this.#opts.createAudio ? this.#opts.createAudio() : new Audio();
    a.preload = "metadata";
    const onDur = () => (this.duration = posDur(a));
    const on = (type: string, fn: () => void) => {
      const w = () => !this.#disposed && this.#target !== null && fn();
      a.addEventListener(type, w);
      this.#cleanups.push(() => a.removeEventListener(type, w));
    };
    on("loadedmetadata", onDur);
    on("durationchange", onDur);
    on(
      "timeupdate",
      () =>
        (this.currentTime =
          Number.isFinite(a.currentTime) && a.currentTime >= 0 ? a.currentTime : 0),
    );
    on("playing", () => this.#markPlaying(a, true));
    on("waiting", () => void (this.status === "playing" && (this.status = "loading")));
    on(
      "pause",
      () =>
        void (
          a.paused &&
          !a.ended &&
          this.status !== "error" &&
          this.status !== "idle" &&
          (this.status = "paused")
        ),
    );
    on("ended", () => this.#resetState());
    on("error", () => (this.status = "error"));
    return (this.#audio = a);
  }
  #resetState = () => {
    this.#target = this.activeLocale = null;
    this.status = "idle";
    this.currentTime = this.duration = 0;
  };
  #setDl(key: string, status: va.VoiceDownloadStatus): void {
    const next = { ...this.#downloads };
    if (status === "idle") delete next[key];
    else next[key] = status;
    this.#downloads = next;
  }
  #startPlay(a: HTMLAudioElement, seq: number, syncDur: boolean): void {
    const live = () => !this.#disposed && this.#playSeq === seq;
    void a.play()?.then(
      () => live() && this.#markPlaying(a, syncDur),
      (err: unknown) => {
        if (live() && !(err instanceof DOMException && err.name === "AbortError"))
          this.status = "error";
      },
    );
  }
  togglePlay = (target: Target, locale: Locale): void => {
    const res = this.#resolve(target.sourceFile, locale);
    if (!res) return;
    if (this.#target?.takeKey === target.takeKey && this.activeLocale === res.locale) {
      if (this.#isLive()) return this.pause();
      if (this.status === "paused" && this.#audio) {
        this.status = this.#audio.readyState >= 3 ? "playing" : "loading";
        return this.#startPlay(this.#audio, ++this.#playSeq, false);
      }
    }
    const a = this.#ensureAudio();
    if (!a) return;
    const [seq, reload] = [
      ++this.#playSeq,
      a.getAttribute("src") !== res.url || this.status === "error",
    ];
    a.pause();
    this.#target = target;
    this.activeLocale = res.locale;
    this.status = "loading";
    this.currentTime = 0;
    this.duration = reload ? 0 : posDur(a);
    if (reload) {
      a.src = res.url;
      a.load();
    } else {
      try {
        a.currentTime = 0;
      } catch {
        this.currentTime = 0;
      }
    }
    this.#startPlay(a, seq, true);
  };
  pause = (): void => {
    this.#playSeq += 1;
    if (this.#audio && !this.#audio.paused) this.#audio.pause();
    if (this.#target && this.#isLive()) this.status = "paused";
  };
  seek = (timeSeconds: number): void => {
    if (!this.#audio || !this.#target) return;
    const t = clamp(Number.isFinite(timeSeconds) ? timeSeconds : 0, 0, Math.max(0, this.duration));
    try {
      this.#audio.currentTime = this.currentTime = t;
    } catch {
      return;
    }
  };
  stop = (): void => {
    this.#playSeq += 1;
    this.#resetState();
    if (!this.#audio) return;
    this.#audio.pause();
    this.#audio.removeAttribute("src");
    this.#audio.load();
  };
  stopIfLocaleNot = (allowed: readonly Locale[]): void => {
    if (this.activeLocale !== null && !allowed.includes(this.activeLocale)) this.stop();
  };
  download = async (takeKey: string, sourceFile: string, locale: Locale): Promise<boolean> => {
    const injected = this.#opts.fetchImpl;
    const noFetch = !injected && typeof globalThis.fetch !== "function";
    if (this.#disposed || noFetch || typeof document === "undefined") return false;
    const res = this.#resolve(sourceFile, locale);
    const dlKey = res ? `${takeKey}::${res.locale}` : "";
    if (!res || this.#downloads[dlKey] === "loading") return false;
    const ac = (this.#dlAborts[dlKey] = new AbortController());
    this.#setDl(dlKey, "loading");
    try {
      const init: RequestInit = { mode: "cors", credentials: "same-origin", signal: ac.signal };
      const resp = await (injected ? injected(res.url, init) : globalThis.fetch(res.url, init));
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const blob = await resp.blob();
      if (this.#disposed || ac.signal.aborted) return false;
      const url = URL.createObjectURL(blob);
      const a = Object.assign(document.createElement("a"), {
        href: url,
        download: res.filename,
        rel: "noopener",
        hidden: true,
      });
      document.body.append(a);
      a.click();
      a.remove();
      const revoke = () => (delete this.#revokeTimers[url], URL.revokeObjectURL(url));
      this.#revokeTimers[url] = setTimeout(revoke, this.#opts.revokeDelayMs ?? 60_000);
      this.#setDl(dlKey, "idle");
      return true;
    } catch {
      if (!this.#disposed && !ac.signal.aborted) this.#setDl(dlKey, "error");
      return false;
    } finally {
      if (this.#dlAborts[dlKey] === ac) delete this.#dlAborts[dlKey];
    }
  };
  dispose = (): void => {
    if (this.#disposed) return;
    this.#disposed = true;
    this.stop();
    this.#cleanups.splice(0).forEach((fn) => fn());
    this.#audio = null;
    drain(this.#dlAborts, (ac) => ac.abort());
    drain(this.#revokeTimers, (t, url) => (clearTimeout(t), URL.revokeObjectURL(url)));
    this.#downloads = {};
  };
}
