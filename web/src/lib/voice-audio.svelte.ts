import type { DialogueVoiceRefView, VoiceConfigView } from "@/generated/types";
import type { Locale } from "@/lib/search-url.ts";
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

export interface VoiceAudioTarget {
  readonly lineKey: string;
  readonly takeKey: string;
  readonly sourceFile: string;
}

export interface VoiceAudioControllerOptions {
  readonly getVoiceConfig: () => VoiceConfigView | null | undefined;
  readonly getVoiceAudio: () => VoiceAudioMap | null | undefined;
  readonly getLocale: () => Locale;
  readonly createAudio?: () => HTMLAudioElement;
  readonly fetchImpl?: typeof fetch;
  readonly revokeDelayMs?: number;
}

const DEFAULT_REVOKE_DELAY_MS = 1000;

function defaultCreateAudio(): HTMLAudioElement {
  return new Audio();
}

function defaultFetch(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
  return globalThis.fetch(input, init);
}

export class VoiceAudioController {
  readonly #getVoiceConfig: () => VoiceConfigView | null | undefined;
  readonly #getVoiceAudio: () => VoiceAudioMap | null | undefined;
  readonly #getLocale: () => Locale;
  readonly #createAudio: () => HTMLAudioElement;
  readonly #fetchImpl: typeof fetch | null;
  readonly #revokeDelayMs: number;

  #manualLang = $state<string | null>(null);
  #activeLineKey = $state<string | null>(null);
  #activeTakeKey = $state<string | null>(null);
  #activeSourceFile = $state<string | null>(null);
  #activeLang = $state<string | null>(null);
  #status = $state<VoicePlaybackStatus>("idle");
  #currentTime = $state<number>(0);
  #duration = $state<number>(0);
  #downloadStates = $state.raw<Readonly<Record<string, VoiceDownloadStatus>>>({});

  #audio: HTMLAudioElement | null = null;
  #audioCleanup: (() => void) | null = null;
  #storageCleanup: (() => void) | null = null;
  #downloadControllers: Record<string, AbortController> = Object.create(null);
  #revokeTimers: Record<string, ReturnType<typeof setTimeout>> = Object.create(null);
  #playSeq = 0;
  #disposed = false;

  constructor(options: VoiceAudioControllerOptions) {
    this.#getVoiceConfig = options.getVoiceConfig;
    this.#getVoiceAudio = options.getVoiceAudio;
    this.#getLocale = options.getLocale;
    this.#createAudio = options.createAudio ?? defaultCreateAudio;
    this.#fetchImpl =
      options.fetchImpl ?? (typeof globalThis.fetch === "function" ? defaultFetch : null);
    this.#revokeDelayMs = options.revokeDelayMs ?? DEFAULT_REVOKE_DELAY_MS;
    this.#manualLang = readStoredVoiceLang();

    if (typeof window !== "undefined") {
      const handleStorage = (event: StorageEvent): void => {
        if (event.key !== null && event.key !== VOICE_LANG_STORAGE_KEY) {
          return;
        }
        const raw = event.key === null ? null : event.newValue;
        const cleaned = typeof raw === "string" ? raw.trim() : "";
        this.#manualLang = cleaned.length > 0 ? cleaned : null;
      };
      window.addEventListener("storage", handleStorage);
      this.#storageCleanup = () => {
        window.removeEventListener("storage", handleStorage);
      };
    }
  }

  get activeLineKey(): string | null {
    return this.#activeLineKey;
  }

  get activeTakeKey(): string | null {
    return this.#activeTakeKey;
  }

  get activeSourceFile(): string | null {
    return this.#activeSourceFile;
  }

  get activeLang(): string | null {
    return this.#activeLang;
  }

  get status(): VoicePlaybackStatus {
    return this.#status;
  }

  get currentTime(): number {
    return this.#currentTime;
  }

  get duration(): number {
    return this.#duration;
  }

  get preferredLang(): string | null {
    return resolvePreferredVoiceLang(this.#getVoiceConfig(), this.#getLocale(), this.#manualLang);
  }

  isLinePlayingOrLoading(lineKey: string): boolean {
    return (
      this.#activeLineKey === lineKey && (this.#status === "playing" || this.#status === "loading")
    );
  }

  isLinePaused(lineKey: string): boolean {
    return this.#activeLineKey === lineKey && this.#status === "paused";
  }

  isLineActive(lineKey: string): boolean {
    return this.#activeLineKey === lineKey && this.#status !== "idle";
  }

  isTakeActive(takeKey: string): boolean {
    return this.#activeTakeKey === takeKey && this.#status !== "idle";
  }

  getTakeStatus(takeKey: string): VoicePlaybackStatus {
    return this.#activeTakeKey === takeKey ? this.#status : "idle";
  }

  getDownloadStatus(takeKey: string, lang: string): VoiceDownloadStatus {
    const key = `${takeKey}::${lang}`;
    return this.#downloadStates[key] ?? "idle";
  }

  resolveLineLang(lineKey: string, voices: readonly DialogueVoiceRefView[]): string | null {
    const available = getAvailableLanguagesForRefs(
      this.#getVoiceConfig(),
      this.#getVoiceAudio(),
      voices,
    );
    if (available.length === 0) {
      return null;
    }
    if (
      this.#activeLineKey === lineKey &&
      this.#activeLang !== null &&
      this.#status !== "idle" &&
      available.includes(this.#activeLang)
    ) {
      return this.#activeLang;
    }
    return resolveEffectiveVoiceLang(this.preferredLang, available);
  }

  selectLanguage = (lang: string, contextLineKey?: string): void => {
    const voiceConfig = this.#getVoiceConfig();
    if (!voiceConfig || !voiceConfig.languages.includes(lang)) {
      return;
    }
    this.#manualLang = lang;
    writeStoredVoiceLang(lang);
    if (
      this.#activeLineKey === null ||
      this.#activeTakeKey === null ||
      this.#activeSourceFile === null
    ) {
      return;
    }
    if (contextLineKey !== undefined && contextLineKey !== this.#activeLineKey) {
      return;
    }
    if (this.#activeLang === lang) {
      return;
    }
    const rev = getVoiceAudioRev(this.#getVoiceAudio(), this.#activeSourceFile, lang);
    if ((this.#status === "playing" || this.#status === "loading") && rev !== null) {
      this.play(
        {
          lineKey: this.#activeLineKey,
          takeKey: this.#activeTakeKey,
          sourceFile: this.#activeSourceFile,
        },
        lang,
      );
      return;
    }
    this.stop();
  };

  #ensureAudio(): HTMLAudioElement | null {
    if (this.#disposed) {
      return null;
    }
    if (this.#audio !== null) {
      return this.#audio;
    }
    if (this.#createAudio === defaultCreateAudio && typeof Audio === "undefined") {
      return null;
    }
    const audio = this.#createAudio();
    audio.crossOrigin = "anonymous";
    audio.preload = "metadata";

    const handleLoadedMetadata = (): void => {
      if (this.#disposed || this.#activeTakeKey === null) {
        return;
      }
      this.#duration = Number.isFinite(audio.duration) && audio.duration > 0 ? audio.duration : 0;
    };

    const handleTimeUpdate = (): void => {
      if (this.#disposed || this.#activeTakeKey === null) {
        return;
      }
      this.#currentTime =
        Number.isFinite(audio.currentTime) && audio.currentTime >= 0 ? audio.currentTime : 0;
    };

    const handlePlaying = (): void => {
      if (this.#disposed || this.#activeTakeKey === null) {
        return;
      }
      this.#status = "playing";
      if (Number.isFinite(audio.duration) && audio.duration > 0) {
        this.#duration = audio.duration;
      }
    };

    const handleWaiting = (): void => {
      if (this.#disposed || this.#activeTakeKey === null) {
        return;
      }
      if (this.#status === "playing") {
        this.#status = "loading";
      }
    };

    const handlePause = (): void => {
      if (this.#disposed || this.#activeTakeKey === null) {
        return;
      }
      if (!audio.ended && this.#status !== "error" && this.#status !== "idle") {
        this.#status = "paused";
      }
    };

    const handleEnded = (): void => {
      if (this.#disposed || this.#activeTakeKey === null) {
        return;
      }
      this.#resetPlaybackState();
    };

    const handleError = (): void => {
      if (this.#disposed || this.#activeTakeKey === null) {
        return;
      }
      this.#status = "error";
    };

    audio.addEventListener("loadedmetadata", handleLoadedMetadata);
    audio.addEventListener("durationchange", handleLoadedMetadata);
    audio.addEventListener("timeupdate", handleTimeUpdate);
    audio.addEventListener("playing", handlePlaying);
    audio.addEventListener("waiting", handleWaiting);
    audio.addEventListener("pause", handlePause);
    audio.addEventListener("ended", handleEnded);
    audio.addEventListener("error", handleError);

    this.#audioCleanup = () => {
      audio.removeEventListener("loadedmetadata", handleLoadedMetadata);
      audio.removeEventListener("durationchange", handleLoadedMetadata);
      audio.removeEventListener("timeupdate", handleTimeUpdate);
      audio.removeEventListener("playing", handlePlaying);
      audio.removeEventListener("waiting", handleWaiting);
      audio.removeEventListener("pause", handlePause);
      audio.removeEventListener("ended", handleEnded);
      audio.removeEventListener("error", handleError);
    };
    this.#audio = audio;
    return audio;
  }

  #resetPlaybackState(): void {
    this.#activeLineKey = null;
    this.#activeTakeKey = null;
    this.#activeSourceFile = null;
    this.#activeLang = null;
    this.#status = "idle";
    this.#currentTime = 0;
    this.#duration = 0;
  }

  #setDownloadStatus(key: string, status: VoiceDownloadStatus): void {
    const next: Record<string, VoiceDownloadStatus> = { ...this.#downloadStates };
    if (status === "idle") {
      delete next[key];
    } else {
      next[key] = status;
    }
    this.#downloadStates = next;
  }

  play = (target: VoiceAudioTarget, lang?: string): void => {
    const voiceConfig = this.#getVoiceConfig();
    const voiceAudio = this.#getVoiceAudio();
    if (!voiceConfig) {
      return;
    }
    const availableLangs = getAvailableLanguagesForRef(voiceConfig, voiceAudio, target.sourceFile);
    const effectiveLang =
      lang !== undefined && availableLangs.includes(lang)
        ? lang
        : resolveEffectiveVoiceLang(this.preferredLang, availableLangs);
    if (effectiveLang === null) {
      return;
    }
    const rev = getVoiceAudioRev(voiceAudio, target.sourceFile, effectiveLang);
    if (rev === null) {
      return;
    }
    const audio = this.#ensureAudio();
    if (audio === null) {
      return;
    }
    const url = buildVoiceAudioUrl(voiceConfig, effectiveLang, target.sourceFile, rev);
    const seq = ++this.#playSeq;
    const wasError = this.#status === "error";
    const sameSrc = audio.getAttribute("src") === url;

    audio.pause();
    audio.crossOrigin = "anonymous";

    this.#activeLineKey = target.lineKey;
    this.#activeTakeKey = target.takeKey;
    this.#activeSourceFile = target.sourceFile;
    this.#activeLang = effectiveLang;
    this.#status = "loading";
    this.#currentTime = 0;
    this.#duration =
      sameSrc && !wasError && Number.isFinite(audio.duration) && audio.duration > 0
        ? audio.duration
        : 0;

    if (!sameSrc || wasError) {
      audio.src = url;
      audio.load();
    } else {
      try {
        audio.currentTime = 0;
      } catch {
        this.#currentTime = 0;
      }
    }

    const playPromise = audio.play();
    if (playPromise !== undefined) {
      void playPromise
        .then(() => {
          if (this.#disposed || this.#playSeq !== seq) {
            return;
          }
          this.#status = "playing";
          if (Number.isFinite(audio.duration) && audio.duration > 0) {
            this.#duration = audio.duration;
          }
        })
        .catch((err: unknown) => {
          if (this.#disposed || this.#playSeq !== seq) {
            return;
          }
          if (err instanceof DOMException && err.name === "AbortError") {
            return;
          }
          this.#status = "error";
        });
    }
  };

  togglePlay = (target: VoiceAudioTarget, lang?: string): void => {
    const voiceConfig = this.#getVoiceConfig();
    const voiceAudio = this.#getVoiceAudio();
    if (!voiceConfig) {
      return;
    }
    const availableLangs = getAvailableLanguagesForRef(voiceConfig, voiceAudio, target.sourceFile);
    const effectiveLang =
      lang !== undefined && availableLangs.includes(lang)
        ? lang
        : resolveEffectiveVoiceLang(this.preferredLang, availableLangs);
    if (effectiveLang === null) {
      return;
    }
    if (this.#activeTakeKey === target.takeKey && this.#activeLang === effectiveLang) {
      if (this.#status === "playing" || this.#status === "loading") {
        this.pause();
        return;
      }
      if (this.#status === "paused" && this.#audio !== null) {
        const seq = ++this.#playSeq;
        this.#status = this.#audio.readyState >= 3 ? "playing" : "loading";
        const playPromise = this.#audio.play();
        if (playPromise !== undefined) {
          void playPromise
            .then(() => {
              if (this.#disposed || this.#playSeq !== seq) {
                return;
              }
              this.#status = "playing";
            })
            .catch((err: unknown) => {
              if (this.#disposed || this.#playSeq !== seq) {
                return;
              }
              if (err instanceof DOMException && err.name === "AbortError") {
                return;
              }
              this.#status = "error";
            });
        }
        return;
      }
    }
    this.play(target, effectiveLang);
  };

  pause = (): void => {
    this.#playSeq += 1;
    if (this.#audio !== null && !this.#audio.paused) {
      this.#audio.pause();
    }
    if (
      this.#activeTakeKey !== null &&
      (this.#status === "playing" || this.#status === "loading")
    ) {
      this.#status = "paused";
    }
  };

  seek = (timeSeconds: number): void => {
    if (this.#audio === null || this.#activeTakeKey === null) {
      return;
    }
    const maxTime = this.#duration > 0 ? this.#duration : 0;
    const clamped = Math.max(0, Math.min(maxTime, Number.isFinite(timeSeconds) ? timeSeconds : 0));
    try {
      this.#audio.currentTime = clamped;
    } catch {
      return;
    }
    this.#currentTime = clamped;
  };

  stop = (): void => {
    this.#playSeq += 1;
    this.#resetPlaybackState();
    if (this.#audio !== null) {
      this.#audio.pause();
      this.#audio.removeAttribute("src");
      this.#audio.load();
    }
  };

  download = async (takeKey: string, sourceFile: string, lang?: string): Promise<boolean> => {
    if (this.#disposed || this.#fetchImpl === null || typeof document === "undefined") {
      return false;
    }
    const voiceConfig = this.#getVoiceConfig();
    const voiceAudio = this.#getVoiceAudio();
    if (!voiceConfig) {
      return false;
    }
    const availableLangs = getAvailableLanguagesForRef(voiceConfig, voiceAudio, sourceFile);
    const effectiveLang =
      lang !== undefined && availableLangs.includes(lang)
        ? lang
        : resolveEffectiveVoiceLang(this.preferredLang, availableLangs);
    if (effectiveLang === null) {
      return false;
    }
    const rev = getVoiceAudioRev(voiceAudio, sourceFile, effectiveLang);
    if (rev === null) {
      return false;
    }
    const downloadKey = `${takeKey}::${effectiveLang}`;
    if (this.#downloadStates[downloadKey] === "loading") {
      return false;
    }
    const url = buildVoiceAudioUrl(voiceConfig, effectiveLang, sourceFile, rev);
    const filename = buildVoiceDownloadFilename(sourceFile, effectiveLang, voiceConfig.ext);
    const controller = new AbortController();
    this.#downloadControllers[downloadKey] = controller;
    this.#setDownloadStatus(downloadKey, "loading");

    const fetchFn = this.#fetchImpl;
    try {
      const response = await fetchFn(url, {
        mode: "cors",
        credentials: "same-origin",
        signal: controller.signal,
      });
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      const blob = await response.blob();
      if (this.#disposed || controller.signal.aborted) {
        return false;
      }
      const objectUrl = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = objectUrl;
      anchor.download = filename;
      anchor.rel = "noopener";
      anchor.hidden = true;
      document.body.append(anchor);
      anchor.click();
      anchor.remove();

      const timer = setTimeout(() => {
        delete this.#revokeTimers[objectUrl];
        URL.revokeObjectURL(objectUrl);
      }, this.#revokeDelayMs);
      this.#revokeTimers[objectUrl] = timer;

      this.#setDownloadStatus(downloadKey, "idle");
      return true;
    } catch {
      if (this.#disposed || controller.signal.aborted) {
        return false;
      }
      this.#setDownloadStatus(downloadKey, "error");
      return false;
    } finally {
      if (this.#downloadControllers[downloadKey] === controller) {
        delete this.#downloadControllers[downloadKey];
      }
    }
  };

  dispose = (): void => {
    if (this.#disposed) {
      return;
    }
    this.#disposed = true;
    this.stop();
    this.#audioCleanup?.();
    this.#audioCleanup = null;
    this.#audio = null;
    this.#storageCleanup?.();
    this.#storageCleanup = null;
    for (const key of Object.keys(this.#downloadControllers)) {
      this.#downloadControllers[key]?.abort();
      delete this.#downloadControllers[key];
    }
    for (const objectUrl of Object.keys(this.#revokeTimers)) {
      const timer = this.#revokeTimers[objectUrl];
      if (timer !== undefined) {
        clearTimeout(timer);
      }
      delete this.#revokeTimers[objectUrl];
      URL.revokeObjectURL(objectUrl);
    }
    this.#downloadStates = {};
  };
}
