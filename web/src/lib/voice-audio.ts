import type { DialogueVoiceRefView, VoiceConfigView } from "@/generated/types";
import { splitVoicePath } from "@/lib/dialogue-script.ts";
import type { Messages } from "@/lib/i18n.svelte.ts";
import type { Locale } from "@/lib/search-url.ts";
import { readStorage, writeStorage } from "@/lib/ui.svelte.ts";

export type VoiceAudioMap = Readonly<Record<string, Readonly<Record<string, string>>>>;
export type VoicePlaybackStatus = "idle" | "loading" | "playing" | "paused" | "error";
export type VoiceDownloadStatus = "idle" | "loading" | "error";
export const VOICE_LANG_STORAGE_KEY = "voice-lang";
type VoiceMsgs = Messages["dialogue"]["voice"];
type KnownVoiceLang = keyof VoiceMsgs["languages"];
type MaybeCfg = VoiceConfigView | null | undefined;
type MaybeAudio = VoiceAudioMap | null | undefined;

const withDot = (ext: string) => (ext.startsWith(".") ? ext : `.${ext}`);
export const normalizeVoiceStem = (src: string) => src.trim().toLowerCase();
export const voiceTakeKey = (lineKey: string, src: string) =>
  `${lineKey}::${normalizeVoiceStem(src)}`;
export const defaultVoiceLangForLocale = (locale: Locale) => (locale === "CHS" ? "zh-cn" : "en-us");
export function getVoiceAudioRev(audio: MaybeAudio, src: string, lang: string): string | null {
  const stem = audio ? normalizeVoiceStem(src) : "";
  const revs = stem && Object.hasOwn(audio!, stem) ? audio![stem] : null;
  const rev = revs && Object.hasOwn(revs, lang) ? revs[lang] : null;
  return typeof rev === "string" && rev.length > 0 ? rev : null;
}
export const getAvailableLanguagesForRefs = (
  cfg: MaybeCfg,
  audio: MaybeAudio,
  voices: readonly DialogueVoiceRefView[],
): readonly string[] =>
  !cfg?.languages.length || !voices.length
    ? []
    : cfg.languages.filter((l) =>
        voices.some((v) => getVoiceAudioRev(audio, v.source_file, l) !== null),
      );
export const getAvailableLanguagesForRef = (cfg: MaybeCfg, audio: MaybeAudio, src: string) =>
  getAvailableLanguagesForRefs(cfg, audio, [{ source_file: src }]);
export function resolvePreferredVoiceLang(cfg: MaybeCfg, locale: Locale, manual: string | null) {
  const langs = cfg?.languages;
  if (!langs?.length) return null;
  if (manual !== null && langs.includes(manual)) return manual;
  const fb = defaultVoiceLangForLocale(locale);
  return langs.includes(fb) ? fb : (langs[0] ?? null);
}
export const resolveEffectiveVoiceLang = (pref: string | null, avail: readonly string[]) =>
  pref !== null && avail.includes(pref) ? pref : (avail[0] ?? null);
export function buildVoiceAudioUrl(cfg: VoiceConfigView, lang: string, src: string, rev: string) {
  const base = cfg.base_url.replace(/\/+$/, "");
  const path = normalizeVoiceStem(src).split("/").filter(Boolean).map(encodeURIComponent).join("/");
  return `${base}/${encodeURIComponent(lang)}/${path}${withDot(cfg.ext)}${rev ? `?v=${encodeURIComponent(rev)}` : ""}`;
}
export const buildVoiceDownloadFilename = (src: string, lang: string, ext: string) =>
  `${splitVoicePath(src.trim()).filename || "voice"}.${lang}${withDot(ext)}`;
export function formatVoiceTime(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds <= 0) return "0:00";
  const s = Math.floor(seconds);
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}
export const formatVoiceDuration = (dur: number) =>
  !Number.isFinite(dur) || dur <= 0 ? "--:--" : formatVoiceTime(dur);
const lookupLang = (lang: string, dict: Readonly<Record<KnownVoiceLang, string>>) => {
  const k = lang.toLowerCase();
  return Object.hasOwn(dict, k) ? dict[k as KnownVoiceLang] : lang;
};
export const getVoiceLanguageLabel = (lang: string, vm: VoiceMsgs) =>
  lookupLang(lang, vm.languages);
export const getVoiceLanguageName = (lang: string, vm: VoiceMsgs) =>
  lookupLang(lang, vm.languageNames);
export const readStoredVoiceLang = () =>
  typeof document === "undefined" ? null : readStorage(VOICE_LANG_STORAGE_KEY)?.trim() || null;
export const writeStoredVoiceLang = (lang: string) =>
  typeof document !== "undefined" && writeStorage(VOICE_LANG_STORAGE_KEY, lang);
