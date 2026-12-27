import type { DialogueVoiceRefView, VoiceConfigView } from "@/generated/types";
import { splitVoicePath } from "@/lib/dialogue-script.ts";
import type { Locale } from "@/lib/search-url.ts";

export type VoiceAudioMap = Readonly<Record<string, Readonly<Record<string, string>>>>;
export type VoicePlaybackStatus = "idle" | "loading" | "playing" | "paused" | "error";
export type VoiceDownloadStatus = "idle" | "loading" | "error";
type MaybeCfg = VoiceConfigView | null | undefined;
type MaybeAudio = VoiceAudioMap | null | undefined;

const withDot = (ext: string) => (ext.startsWith(".") ? ext : `.${ext}`);
export const normalizeVoiceStem = (src: string) => src.trim().toLowerCase();
export const voiceTakeKey = (lineKey: string, src: string) =>
  `${lineKey}::${normalizeVoiceStem(src)}`;
export const voiceLangForLocale = (locale: Locale) => (locale === "CHS" ? "zh-cn" : "en-us");
export function resolveVoiceLangForLocale(cfg: MaybeCfg, locale: Locale): string | null {
  const lang = voiceLangForLocale(locale);
  return cfg?.languages.includes(lang) ? lang : null;
}
export function getVoiceAudioRev(audio: MaybeAudio, src: string, lang: string): string | null {
  const stem = audio ? normalizeVoiceStem(src) : "";
  const revs = stem && Object.hasOwn(audio!, stem) ? audio![stem] : null;
  const rev = revs && Object.hasOwn(revs, lang) ? revs[lang] : null;
  return typeof rev === "string" && rev.length > 0 ? rev : null;
}
export function hasVoiceAudioForRef(
  cfg: MaybeCfg,
  audio: MaybeAudio,
  src: string,
  locale: Locale,
): boolean {
  const lang = resolveVoiceLangForLocale(cfg, locale);
  return lang !== null && getVoiceAudioRev(audio, src, lang) !== null;
}
export function hasVoiceAudioForRefs(
  cfg: MaybeCfg,
  audio: MaybeAudio,
  voices: readonly DialogueVoiceRefView[],
  locale: Locale,
): boolean {
  const lang = resolveVoiceLangForLocale(cfg, locale);
  return lang !== null && voices.some((v) => getVoiceAudioRev(audio, v.source_file, lang) !== null);
}
export const isGenderedTwinRefs = (voices: readonly DialogueVoiceRefView[]): boolean =>
  voices.length === 2 && voices.some((v) => v.gender === 2) && voices.some((v) => v.gender === 1);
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
