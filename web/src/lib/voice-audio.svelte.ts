import type { DialogueVoiceRefView, VoiceConfigView } from "@/generated/types";
import type { Locale } from "@/lib/search-url.ts";
import { subscribeStorage } from "@/lib/ui.svelte.ts";
import { clamp } from "@/lib/utils.ts";
import * as va from "@/lib/voice-audio.ts";

type Target = Readonly<{ lineKey: string; takeKey: string; sourceFile: string }>;
type Options = Readonly<{
  getVoiceConfig: () => VoiceConfigView | null | undefined;
  getVoiceAudio: () => va.VoiceAudioMap | null | undefined;
  getLocale: () => Locale;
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
  #manualLang = $state<string | null>(null);
  #target = $state.raw<Target | null>(null);
  activeLineKey = $derived(this.#target?.lineKey ?? null);
  activeTakeKey = $derived(this.#target?.takeKey ?? null);
  activeLang = $state<string | null>(null);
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
    this.#manualLang = va.readStoredVoiceLang();
    this.#cleanups.push(
      subscribeStorage(va.VOICE_LANG_STORAGE_KEY, (v) => (this.#manualLang = v?.trim() || null)),
    );
  }
  get preferredLang(): string | null {
    return va.resolvePreferredVoiceLang(
      this.#opts.getVoiceConfig(),
      this.#opts.getLocale(),
      this.#manualLang,
    );
  }
  #isLive = () => this.status === "playing" || this.status === "loading";
  isLinePlayingOrLoading = (k: string) => this.#target?.lineKey === k && this.#isLive();
  isLinePaused = (k: string) => this.#target?.lineKey === k && this.status === "paused";
  isTakeActive = (k: string) => this.#target?.takeKey === k && this.status !== "idle";
  getTakeStatus = (k: string): va.VoicePlaybackStatus =>
    this.#target?.takeKey === k ? this.status : "idle";
  getDownloadStatus = (k: string, lang: string): va.VoiceDownloadStatus =>
    this.#downloads[`${k}::${lang}`] ?? "idle";

  resolveLineLang(lineKey: string, voices: readonly DialogueVoiceRefView[]): string | null {
    const avail = va.getAvailableLanguagesForRefs(
      this.#opts.getVoiceConfig(),
      this.#opts.getVoiceAudio(),
      voices,
    );
    if (!avail.length) return null;
    if (
      this.#target?.lineKey === lineKey &&
      this.activeLang &&
      this.status !== "idle" &&
      avail.includes(this.activeLang)
    )
      return this.activeLang;
    return va.resolveEffectiveVoiceLang(this.preferredLang, avail);
  }
  selectLanguage = (lang: string, contextLineKey?: string): void => {
    if (!this.#opts.getVoiceConfig()?.languages.includes(lang)) return;
    va.writeStoredVoiceLang((this.#manualLang = lang));
    const t = this.#target;
    if (
      !t ||
      (contextLineKey !== undefined && contextLineKey !== t.lineKey) ||
      this.activeLang === lang
    )
      return;
    if (
      this.#isLive() &&
      va.getVoiceAudioRev(this.#opts.getVoiceAudio(), t.sourceFile, lang) !== null
    )
      this.#play(t, lang, false);
    else this.stop();
  };
  #resolve(src: string, lang?: string) {
    const [cfg, map] = [this.#opts.getVoiceConfig(), this.#opts.getVoiceAudio()];
    if (!cfg) return null;
    const avail = va.getAvailableLanguagesForRef(cfg, map, src);
    const eff =
      lang && avail.includes(lang) ? lang : va.resolveEffectiveVoiceLang(this.preferredLang, avail);
    const rev = eff ? va.getVoiceAudioRev(map, src, eff) : null;
    if (!eff || !rev) return null;
    const url = va.buildVoiceAudioUrl(cfg, eff, src, rev);
    return { lang: eff, url, filename: va.buildVoiceDownloadFilename(src, eff, cfg.ext) };
  }
  #markPlaying = (a: HTMLAudioElement, syncDur: boolean) => {
    this.status = "playing";
    if (syncDur) this.duration = posDur(a) || this.duration;
  };
  #ensureAudio(): HTMLAudioElement | null {
    if (this.#disposed || (!this.#opts.createAudio && typeof Audio === "undefined")) return null;
    if (this.#audio) return this.#audio;
    const a = this.#opts.createAudio ? this.#opts.createAudio() : new Audio();
    a.crossOrigin = "anonymous";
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
    this.#target = this.activeLang = null;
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
  #play(target: Target, lang: string | undefined, toggle: boolean): void {
    const res = this.#resolve(target.sourceFile, lang);
    if (!res) return;
    if (toggle && this.#target?.takeKey === target.takeKey && this.activeLang === res.lang) {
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
    a.crossOrigin = "anonymous";
    this.#target = target;
    this.activeLang = res.lang;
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
  }
  play = (target: Target, lang?: string) => this.#play(target, lang, false);
  togglePlay = (target: Target, lang?: string) => this.#play(target, lang, true);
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
  download = async (takeKey: string, sourceFile: string, lang?: string): Promise<boolean> => {
    const injected = this.#opts.fetchImpl;
    const noFetch = !injected && typeof globalThis.fetch !== "function";
    if (this.#disposed || noFetch || typeof document === "undefined") return false;
    const res = this.#resolve(sourceFile, lang);
    const dlKey = res ? `${takeKey}::${res.lang}` : "";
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
      this.#revokeTimers[url] = setTimeout(revoke, this.#opts.revokeDelayMs ?? 1000);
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
