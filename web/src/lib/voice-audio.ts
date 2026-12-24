import type { DialogueVoiceRefView, VoiceConfigView } from "@/generated/types";
import { splitVoicePath } from "@/lib/dialogue-script.ts";
import type { Messages } from "@/lib/i18n.svelte.ts";
import type { Locale } from "@/lib/search-url.ts";

export type VoiceAudioMap = Readonly<Record<string, Readonly<Record<string, string>>>>;
export type VoicePlaybackStatus = "idle" | "loading" | "playing" | "paused" | "error";
export type VoiceDownloadStatus = "idle" | "loading" | "error";

export const VOICE_LANG_STORAGE_KEY = "voice-lang";

type KnownVoiceLang = keyof Messages["dialogue"]["voice"]["languages"];

function isKnownVoiceLang(
  lang: string,
  catalog: Messages["dialogue"]["voice"]["languages"],
): lang is KnownVoiceLang {
  return Object.hasOwn(catalog, lang);
}

export function normalizeVoiceStem(sourceFile: string): string {
  return sourceFile.trim().toLowerCase();
}

export function voiceTakeKey(lineKey: string, sourceFile: string): string {
  return `${lineKey}::${normalizeVoiceStem(sourceFile)}`;
}

export function getVoiceAudioRevs(
  voiceAudio: VoiceAudioMap | null | undefined,
  sourceFile: string,
): Readonly<Record<string, string>> | null {
  if (!voiceAudio) {
    return null;
  }
  const stem = normalizeVoiceStem(sourceFile);
  if (stem.length === 0 || !Object.hasOwn(voiceAudio, stem)) {
    return null;
  }
  const entry = voiceAudio[stem];
  return entry ?? null;
}

export function getVoiceAudioRev(
  voiceAudio: VoiceAudioMap | null | undefined,
  sourceFile: string,
  lang: string,
): string | null {
  const revs = getVoiceAudioRevs(voiceAudio, sourceFile);
  if (revs === null || !Object.hasOwn(revs, lang)) {
    return null;
  }
  const rev = revs[lang];
  return typeof rev === "string" && rev.length > 0 ? rev : null;
}

export function getAvailableLanguagesForRef(
  voiceConfig: VoiceConfigView | null | undefined,
  voiceAudio: VoiceAudioMap | null | undefined,
  sourceFile: string,
): readonly string[] {
  if (!voiceConfig || voiceConfig.languages.length === 0) {
    return [];
  }
  const revs = getVoiceAudioRevs(voiceAudio, sourceFile);
  if (revs === null) {
    return [];
  }
  return voiceConfig.languages.filter(
    (lang) => Object.hasOwn(revs, lang) && typeof revs[lang] === "string" && revs[lang].length > 0,
  );
}

export function getAvailableLanguagesForRefs(
  voiceConfig: VoiceConfigView | null | undefined,
  voiceAudio: VoiceAudioMap | null | undefined,
  voices: readonly DialogueVoiceRefView[],
): readonly string[] {
  if (!voiceConfig || voiceConfig.languages.length === 0 || voices.length === 0) {
    return [];
  }
  return voiceConfig.languages.filter((lang) =>
    voices.some((voice) => getVoiceAudioRev(voiceAudio, voice.source_file, lang) !== null),
  );
}

export function defaultVoiceLangForLocale(locale: Locale): string {
  return locale === "CHS" ? "zh-cn" : "en-us";
}

export function resolvePreferredVoiceLang(
  voiceConfig: VoiceConfigView | null | undefined,
  locale: Locale,
  manualLang: string | null,
): string | null {
  if (!voiceConfig || voiceConfig.languages.length === 0) {
    return null;
  }
  if (manualLang !== null && voiceConfig.languages.includes(manualLang)) {
    return manualLang;
  }
  const localeDefault = defaultVoiceLangForLocale(locale);
  if (voiceConfig.languages.includes(localeDefault)) {
    return localeDefault;
  }
  return voiceConfig.languages[0] ?? null;
}

export function resolveEffectiveVoiceLang(
  preferredLang: string | null,
  availableLangs: readonly string[],
): string | null {
  if (availableLangs.length === 0) {
    return null;
  }
  if (preferredLang !== null && availableLangs.includes(preferredLang)) {
    return preferredLang;
  }
  return availableLangs[0] ?? null;
}

export function buildVoiceAudioUrl(
  voiceConfig: VoiceConfigView,
  lang: string,
  sourceFile: string,
  rev: string,
): string {
  const baseUrl = voiceConfig.base_url.replace(/\/+$/, "");
  const encodedPath = normalizeVoiceStem(sourceFile)
    .split("/")
    .filter((segment) => segment.length > 0)
    .map((segment) => encodeURIComponent(segment))
    .join("/");
  const ext = voiceConfig.ext.startsWith(".") ? voiceConfig.ext : `.${voiceConfig.ext}`;
  const query = rev.length > 0 ? `?v=${encodeURIComponent(rev)}` : "";
  return `${baseUrl}/${encodeURIComponent(lang)}/${encodedPath}${ext}${query}`;
}

export function buildVoiceDownloadFilename(sourceFile: string, lang: string, ext: string): string {
  const { filename } = splitVoicePath(sourceFile.trim());
  const normalizedExt = ext.startsWith(".") ? ext : `.${ext}`;
  const safeBase = filename.length > 0 ? filename : "voice";
  return `${safeBase}.${lang}${normalizedExt}`;
}

export function formatVoiceTime(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds <= 0) {
    return "0:00";
  }
  const totalSeconds = Math.floor(seconds);
  const mins = Math.floor(totalSeconds / 60);
  const secs = totalSeconds % 60;
  return `${mins}:${String(secs).padStart(2, "0")}`;
}

export function formatVoiceDuration(duration: number): string {
  if (!Number.isFinite(duration) || duration <= 0) {
    return "--:--";
  }
  return formatVoiceTime(duration);
}

export function getVoiceLanguageLabel(
  lang: string,
  voiceMessages: Messages["dialogue"]["voice"],
): string {
  const lowered = lang.toLowerCase();
  if (isKnownVoiceLang(lowered, voiceMessages.languages)) {
    return voiceMessages.languages[lowered];
  }
  return lang;
}

export function getVoiceLanguageName(
  lang: string,
  voiceMessages: Messages["dialogue"]["voice"],
): string {
  const lowered = lang.toLowerCase();
  if (isKnownVoiceLang(lowered, voiceMessages.languages)) {
    return voiceMessages.languageNames[lowered];
  }
  return lang;
}

function isBrowser(): boolean {
  return typeof window !== "undefined" && typeof document !== "undefined";
}

export function readStoredVoiceLang(): string | null {
  if (!isBrowser()) {
    return null;
  }
  try {
    const raw = window.localStorage.getItem(VOICE_LANG_STORAGE_KEY);
    if (typeof raw !== "string") {
      return null;
    }
    const cleaned = raw.trim();
    return cleaned.length > 0 ? cleaned : null;
  } catch {
    return null;
  }
}

export function writeStoredVoiceLang(lang: string): boolean {
  if (!isBrowser()) {
    return false;
  }
  try {
    window.localStorage.setItem(VOICE_LANG_STORAGE_KEY, lang);
    return true;
  } catch {
    return false;
  }
}
