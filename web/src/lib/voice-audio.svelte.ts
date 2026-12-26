import type { DialogueVoiceRefView, VoiceConfigView } from "@/generated/types";
import type { Locale } from "@/lib/search-url.ts";
import { subscribeStorage } from "@/lib/ui.svelte.ts";
import {
  buildVoiceAudioUrl,
  buildVoiceDownloadFilename,
  getAvailableLanguagesForRef,
  getAvailableLanguagesForRefs,
  getVoiceAudioRev,
  readStoredVoiceLang,
  resolveEffectiveVoiceLang,
  resolvePreferredVoiceLang,
  VOICE_LANG_STORAGE_KEY,
  writeStoredVoiceLang,
  type VoiceAudioMap,
  type VoiceDownloadStatus,
  type VoicePlaybackStatus,
} from "@/lib/voice-audio.ts";

interface VoiceAudioTarget {
  readonly lineKey: string;
  readonly takeKey: string;
  readonly sourceFile: string;
}

interface VoiceAudioControllerOptions {
  readonly getVoiceConfig: () => VoiceConfigView | null | undefined;
  readonly getVoiceAudio: () => VoiceAudioMap | null | undefined;
  readonly getLocale: () => Locale;
  readonly createAudio?: () => HTMLAudioElement;
  readonly fetchImpl?: typeof fetch;
  readonly revokeDelayMs?: number;
}

const posDur = (audio: HTMLAudioElement): number =>
  Number.isFinite(audio.duration) && audio.duration > 0 ? audio.duration : 0;

export class VoiceAudioController {
  readonly #opts: VoiceAudioControllerOptions;
  #manualLang = $state<string | null>(null);
  activeLineKey = $state<string | null>(null);
  activeTakeKey = $state<string | null>(null);
  activeLang = $state<string | null>(null);
  status = $state<VoicePlaybackStatus>("idle");
  currentTime = $state(0);
  duration = $state(0);
  #downloadStates = $state.raw<Readonly<Record<string, VoiceDownloadStatus>>>({});

  #activeSourceFile: string | null = null;
  #audio: HTMLAudioElement | null = null;
  #audioCleanup: (() => void) | null = null;
  #storageCleanup: (() => void) | null = null;
  #downloadControllers: Record<string, AbortController> = Object.create(null);
  #revokeTimers: Record<string, ReturnType<typeof setTimeout>> = Object.create(null);
  #playSeq = 0;
  #disposed = false;

  constructor(options: VoiceAudioControllerOptions) {
    this.#opts = options;
    this.#manualLang = readStoredVoiceLang();
    this.#storageCleanup = subscribeStorage(VOICE_LANG_STORAGE_KEY, (value) => {
      this.#manualLang = value?.trim() || null;
    });
  }

  get preferredLang(): string | null {
    return resolvePreferredVoiceLang(
      this.#opts.getVoiceConfig(),
      this.#opts.getLocale(),
      this.#manualLang,
    );
  }

  isLinePlayingOrLoading = (lineKey: string): boolean =>
    this.activeLineKey === lineKey && (this.status === "playing" || this.status === "loading");
  isLinePaused = (lineKey: string): boolean =>
    this.activeLineKey === lineKey && this.status === "paused";
  isTakeActive = (takeKey: string): boolean =>
    this.activeTakeKey === takeKey && this.status !== "idle";
  getTakeStatus = (takeKey: string): VoicePlaybackStatus =>
    this.activeTakeKey === takeKey ? this.status : "idle";
  getDownloadStatus = (takeKey: string, lang: string): VoiceDownloadStatus =>
    this.#downloadStates[`${takeKey}::${lang}`] ?? "idle";

  resolveLineLang(lineKey: string, voices: readonly DialogueVoiceRefView[]): string | null {
    const avail = getAvailableLanguagesForRefs(
      this.#opts.getVoiceConfig(),
      this.#opts.getVoiceAudio(),
      voices,
    );
    if (!avail.length) return null;
    if (
      this.activeLineKey === lineKey &&
      this.activeLang !== null &&
      this.status !== "idle" &&
      avail.includes(this.activeLang)
    ) {
      return this.activeLang;
    }
    return resolveEffectiveVoiceLang(this.preferredLang, avail);
  }

  selectLanguage = (lang: string, contextLineKey?: string): void => {
    if (!this.#opts.getVoiceConfig()?.languages.includes(lang)) return;
    this.#manualLang = lang;
    writeStoredVoiceLang(lang);
    if (
      this.activeLineKey === null ||
      this.activeTakeKey === null ||
      this.#activeSourceFile === null ||
      (contextLineKey !== undefined && contextLineKey !== this.activeLineKey) ||
      this.activeLang === lang
    ) {
      return;
    }
    const rev = getVoiceAudioRev(this.#opts.getVoiceAudio(), this.#activeSourceFile, lang);
    if ((this.status === "playing" || this.status === "loading") && rev !== null) {
      this.play(
        {
          lineKey: this.activeLineKey,
          takeKey: this.activeTakeKey,
          sourceFile: this.#activeSourceFile,
        },
        lang,
      );
    } else {
      this.stop();
    }
  };

  #resolveTarget(sourceFile: string, lang?: string) {
    const cfg = this.#opts.getVoiceConfig();
    if (!cfg) return null;
    const voiceAudio = this.#opts.getVoiceAudio();
    const avail = getAvailableLanguagesForRef(cfg, voiceAudio, sourceFile);
    const effectiveLang =
      lang !== undefined && avail.includes(lang)
        ? lang
        : resolveEffectiveVoiceLang(this.preferredLang, avail);
    const rev =
      effectiveLang !== null ? getVoiceAudioRev(voiceAudio, sourceFile, effectiveLang) : null;
    return effectiveLang !== null && rev !== null
      ? {
          effectiveLang,
          url: buildVoiceAudioUrl(cfg, effectiveLang, sourceFile, rev),
          filename: buildVoiceDownloadFilename(sourceFile, effectiveLang, cfg.ext),
        }
      : null;
  }

  #ensureAudio(): HTMLAudioElement | null {
    if (this.#disposed || (!this.#opts.createAudio && typeof Audio === "undefined")) return null;
    if (this.#audio) return this.#audio;
    const audio = this.#opts.createAudio ? this.#opts.createAudio() : new Audio();
    audio.crossOrigin = "anonymous";
    audio.preload = "metadata";
    const onDuration = () => {
      this.duration = posDur(audio);
    };
    const handlers: Readonly<Record<string, () => void>> = {
      loadedmetadata: onDuration,
      durationchange: onDuration,
      timeupdate: () => {
        this.currentTime =
          Number.isFinite(audio.currentTime) && audio.currentTime >= 0 ? audio.currentTime : 0;
      },
      playing: () => {
        this.status = "playing";
        const d = posDur(audio);
        if (d > 0) this.duration = d;
      },
      waiting: () => {
        if (this.status === "playing") this.status = "loading";
      },
      pause: () => {
        if (!audio.ended && this.status !== "error" && this.status !== "idle")
          this.status = "paused";
      },
      ended: () => this.#resetState(),
      error: () => {
        this.status = "error";
      },
    };
    const bound = Object.entries(handlers).map(([type, fn]) => {
      const wrapped = () => {
        if (!this.#disposed && this.activeTakeKey !== null) fn();
      };
      audio.addEventListener(type, wrapped);
      return [type, wrapped] as const;
    });
    this.#audioCleanup = () => bound.forEach(([type, fn]) => audio.removeEventListener(type, fn));
    return (this.#audio = audio);
  }

  #resetState(): void {
    this.activeLineKey = this.activeTakeKey = this.#activeSourceFile = this.activeLang = null;
    this.status = "idle";
    this.currentTime = this.duration = 0;
  }

  #setDownloadStatus(key: string, status: VoiceDownloadStatus): void {
    const next: Record<string, VoiceDownloadStatus> = { ...this.#downloadStates };
    if (status === "idle") delete next[key];
    else next[key] = status;
    this.#downloadStates = next;
  }

  #startPlay(audio: HTMLAudioElement, seq: number, syncDuration: boolean): void {
    void audio.play()?.then(
      () => {
        if (this.#disposed || this.#playSeq !== seq) return;
        this.status = "playing";
        if (syncDuration) {
          const d = posDur(audio);
          if (d > 0) this.duration = d;
        }
      },
      (err: unknown) => {
        if (this.#disposed || this.#playSeq !== seq) return;
        if (!(err instanceof DOMException && err.name === "AbortError")) this.status = "error";
      },
    );
  }

  #playResolved(
    target: VoiceAudioTarget,
    resolved: { readonly effectiveLang: string; readonly url: string },
  ): void {
    const audio = this.#ensureAudio();
    if (!audio) return;
    const seq = ++this.#playSeq;
    const reload = audio.getAttribute("src") !== resolved.url || this.status === "error";
    audio.pause();
    audio.crossOrigin = "anonymous";
    this.activeLineKey = target.lineKey;
    this.activeTakeKey = target.takeKey;
    this.#activeSourceFile = target.sourceFile;
    this.activeLang = resolved.effectiveLang;
    this.status = "loading";
    this.currentTime = 0;
    this.duration = reload ? 0 : posDur(audio);
    if (reload) {
      audio.src = resolved.url;
      audio.load();
    } else {
      try {
        audio.currentTime = 0;
      } catch {
        this.currentTime = 0;
      }
    }
    this.#startPlay(audio, seq, true);
  }

  play = (target: VoiceAudioTarget, lang?: string): void => {
    const resolved = this.#resolveTarget(target.sourceFile, lang);
    if (resolved) this.#playResolved(target, resolved);
  };

  togglePlay = (target: VoiceAudioTarget, lang?: string): void => {
    const resolved = this.#resolveTarget(target.sourceFile, lang);
    if (!resolved) return;
    if (this.activeTakeKey === target.takeKey && this.activeLang === resolved.effectiveLang) {
      if (this.status === "playing" || this.status === "loading") {
        this.pause();
        return;
      }
      if (this.status === "paused" && this.#audio) {
        const seq = ++this.#playSeq;
        this.status = this.#audio.readyState >= 3 ? "playing" : "loading";
        this.#startPlay(this.#audio, seq, false);
        return;
      }
    }
    this.#playResolved(target, resolved);
  };

  pause = (): void => {
    this.#playSeq += 1;
    if (this.#audio && !this.#audio.paused) this.#audio.pause();
    if (this.activeTakeKey !== null && (this.status === "playing" || this.status === "loading")) {
      this.status = "paused";
    }
  };

  seek = (timeSeconds: number): void => {
    if (!this.#audio || this.activeTakeKey === null) return;
    const clamped = Math.max(
      0,
      Math.min(
        this.duration > 0 ? this.duration : 0,
        Number.isFinite(timeSeconds) ? timeSeconds : 0,
      ),
    );
    try {
      this.#audio.currentTime = clamped;
      this.currentTime = clamped;
    } catch {
      return;
    }
  };

  stop = (): void => {
    this.#playSeq += 1;
    this.#resetState();
    if (this.#audio) {
      this.#audio.pause();
      this.#audio.removeAttribute("src");
      this.#audio.load();
    }
  };

  download = async (takeKey: string, sourceFile: string, lang?: string): Promise<boolean> => {
    const injected = this.#opts.fetchImpl;
    if (
      this.#disposed ||
      (!injected && typeof globalThis.fetch !== "function") ||
      typeof document === "undefined"
    ) {
      return false;
    }
    const resolved = this.#resolveTarget(sourceFile, lang);
    if (!resolved) return false;
    const dlKey = `${takeKey}::${resolved.effectiveLang}`;
    if (this.#downloadStates[dlKey] === "loading") return false;
    const ac = new AbortController();
    this.#downloadControllers[dlKey] = ac;
    this.#setDownloadStatus(dlKey, "loading");
    try {
      const init: RequestInit = { mode: "cors", credentials: "same-origin", signal: ac.signal };
      const res = await (injected
        ? injected(resolved.url, init)
        : globalThis.fetch(resolved.url, init));
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const blob = await res.blob();
      if (this.#disposed || ac.signal.aborted) return false;
      const objectUrl = URL.createObjectURL(blob);
      const a = Object.assign(document.createElement("a"), {
        href: objectUrl,
        download: resolved.filename,
        rel: "noopener",
        hidden: true,
      });
      document.body.append(a);
      a.click();
      a.remove();
      this.#revokeTimers[objectUrl] = setTimeout(() => {
        delete this.#revokeTimers[objectUrl];
        URL.revokeObjectURL(objectUrl);
      }, this.#opts.revokeDelayMs ?? 1000);
      this.#setDownloadStatus(dlKey, "idle");
      return true;
    } catch {
      if (!this.#disposed && !ac.signal.aborted) this.#setDownloadStatus(dlKey, "error");
      return false;
    } finally {
      if (this.#downloadControllers[dlKey] === ac) delete this.#downloadControllers[dlKey];
    }
  };

  dispose = (): void => {
    if (this.#disposed) return;
    this.#disposed = true;
    this.stop();
    this.#audioCleanup?.();
    this.#storageCleanup?.();
    this.#audioCleanup = this.#storageCleanup = this.#audio = null;
    for (const k of Object.keys(this.#downloadControllers)) {
      this.#downloadControllers[k]?.abort();
      delete this.#downloadControllers[k];
    }
    for (const url of Object.keys(this.#revokeTimers)) {
      clearTimeout(this.#revokeTimers[url]);
      delete this.#revokeTimers[url];
      URL.revokeObjectURL(url);
    }
    this.#downloadStates = {};
  };
}
