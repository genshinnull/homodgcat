import { formatVoiceCueLabel } from "@/lib/dialogue-script.ts";
import type { Locale } from "@/lib/search-url.ts";

export const DEPTH_MARGIN = ["", "", "ml-3", "ml-6", "ml-9"] as const;

export const localeToHtmlLang = (locale: Locale): "zh-Hans" | "en" =>
  locale === "CHS" ? "zh-Hans" : "en";

export const formatTitleVariant = (name: string, locale: Locale): string =>
  locale === "CHS" ? `「${name}」` : `(${name})`;

export const buildChapterLabel = (
  chapterNum?: string | null,
  chapterTitle?: string | null,
): string => [chapterNum, chapterTitle].filter(Boolean).join(" ");

export function matchesVoiceCueQuery(
  cue: {
    readonly voice_dir: string;
    readonly voice_token: string;
    readonly sample_file?: string | null;
  },
  query: string,
): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  return [formatVoiceCueLabel(cue), cue.voice_dir, cue.voice_token, cue.sample_file ?? ""].some(
    (s) => s.toLowerCase().includes(q),
  );
}
