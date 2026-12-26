import type { DialogueVoiceRefView, VoiceConfigView } from "@/generated/types";
import { splitVoicePath } from "@/lib/dialogue-script.ts";
import type { Messages } from "@/lib/i18n.svelte.ts";
import type { Locale } from "@/lib/search-url.ts";
import { readStorage, writeStorage } from "@/lib/ui.svelte.ts";

export type VoiceAudioMap = Readonly<Record<string, Readonly<Record<string, string>>>>;
export type VoicePlaybackStatus = "idle" | "loading" | "playing" | "paused" | "error";
export type VoiceDownloadStatus = "idle" | "loading" | "error";
export const VOICE_LANG_STORAGE_KEY = "voice-lang";

type KnownVoiceLang = keyof Messages["dialogue"]["voice"]["languages"];

export const normalizeVoiceStem = (sourceFile: string): string => sourceFile.trim().toLowerCase();
export const voiceTakeKey = (lineKey: string, sourceFile: string): string =>
  `${lineKey}::${normalizeVoiceStem(sourceFile)}`;

function getRevs(
  voiceAudio: VoiceAudioMap | null | undefined,
  sourceFile: string,
): Readonly<Record<string, string>> | null {
  const stem = voiceAudio ? normalizeVoiceStem(sourceFile) : "";
  return stem && Object.hasOwn(voiceAudio!, stem) ? (voiceAudio![stem] ?? null) : null;
}

export function getVoiceAudioRev(
  voiceAudio: VoiceAudioMap | null | undefined,
  sourceFile: string,
  lang: string,
): string | null {
  const revs = getRevs(voiceAudio, sourceFile);
  const rev = revs && Object.hasOwn(revs, lang) ? revs[lang] : null;
  return typeof rev === "string" && rev.length > 0 ? rev : null;
}

export const getAvailableLanguagesForRef = (
  voiceConfig: VoiceConfigView | null | undefined,
  voiceAudio: VoiceAudioMap | null | undefined,
  sourceFile: string,
): readonly string[] => {
  const revs = voiceConfig?.languages.length ? getRevs(voiceAudio, sourceFile) : null;
  return revs
    ? voiceConfig!.languages.filter(
        (lang) =>
          Object.hasOwn(revs, lang) && typeof revs[lang] === "string" && revs[lang].length > 0,
      )
    : [];
};

export const getAvailableLanguagesForRefs = (
  voiceConfig: VoiceConfigView | null | undefined,
  voiceAudio: VoiceAudioMap | null | undefined,
  voices: readonly DialogueVoiceRefView[],
): readonly string[] =>
  !voiceConfig?.languages.length || !voices.length
    ? []
    : voiceConfig.languages.filter((lang) =>
        voices.some((v) => getVoiceAudioRev(voiceAudio, v.source_file, lang) !== null),
      );

export const defaultVoiceLangForLocale = (locale: Locale): string =>
  locale === "CHS" ? "zh-cn" : "en-us";

export function resolvePreferredVoiceLang(
  voiceConfig: VoiceConfigView | null | undefined,
  locale: Locale,
  manualLang: string | null,
): string | null {
  const langs = voiceConfig?.languages;
  if (!langs?.length) return null;
  if (manualLang !== null && langs.includes(manualLang)) return manualLang;
  const fallback = defaultVoiceLangForLocale(locale);
  return langs.includes(fallback) ? fallback : (langs[0] ?? null);
}

export const resolveEffectiveVoiceLang = (
  preferredLang: string | null,
  availableLangs: readonly string[],
): string | null =>
  preferredLang !== null && availableLangs.includes(preferredLang)
    ? preferredLang
    : (availableLangs[0] ?? null);

export function buildVoiceAudioUrl(
  voiceConfig: VoiceConfigView,
  lang: string,
  sourceFile: string,
  rev: string,
): string {
  const baseUrl = voiceConfig.base_url.replace(/\/+$/, "");
  const path = normalizeVoiceStem(sourceFile)
    .split("/")
    .filter(Boolean)
    .map(encodeURIComponent)
    .join("/");
  const ext = voiceConfig.ext.startsWith(".") ? voiceConfig.ext : `.${voiceConfig.ext}`;
  return `${baseUrl}/${encodeURIComponent(lang)}/${path}${ext}${rev ? `?v=${encodeURIComponent(rev)}` : ""}`;
}

export function buildVoiceDownloadFilename(sourceFile: string, lang: string, ext: string): string {
  const { filename } = splitVoicePath(sourceFile.trim());
  return `${filename || "voice"}.${lang}${ext.startsWith(".") ? ext : `.${ext}`}`;
}

export function formatVoiceTime(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds <= 0) return "0:00";
  const s = Math.floor(seconds);
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

export const formatVoiceDuration = (duration: number): string =>
  !Number.isFinite(duration) || duration <= 0 ? "--:--" : formatVoiceTime(duration);

const lookupLang = (lang: string, dict: Readonly<Record<KnownVoiceLang, string>>): string => {
  const k = lang.toLowerCase();
  return Object.hasOwn(dict, k) ? dict[k as KnownVoiceLang] : lang;
};

export const getVoiceLanguageLabel = (
  lang: string,
  voiceMessages: Messages["dialogue"]["voice"],
): string => lookupLang(lang, voiceMessages.languages);

export const getVoiceLanguageName = (
  lang: string,
  voiceMessages: Messages["dialogue"]["voice"],
): string => lookupLang(lang, voiceMessages.languageNames);

export const readStoredVoiceLang = (): string | null =>
  typeof document === "undefined" ? null : readStorage(VOICE_LANG_STORAGE_KEY)?.trim() || null;

export const writeStoredVoiceLang = (lang: string): boolean =>
  typeof document !== "undefined" && writeStorage(VOICE_LANG_STORAGE_KEY, lang);
