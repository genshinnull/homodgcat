import { readStorage, subscribeStorage, writeStorage } from "@/lib/ui.svelte.ts";

type ColorScheme = "light" | "dark";
type ThemePreference = "system" | ColorScheme;

const STORAGE_KEY = "color-scheme";
const parsePref = (v: string | null | undefined): ThemePreference =>
  v === "light" || v === "dark" ? v : "system";
const getMeta = (): HTMLMetaElement | null =>
  typeof document === "undefined"
    ? null
    : document.querySelector<HTMLMetaElement>('meta[name="color-scheme"]');

function writeMeta(pref: ThemePreference): void {
  if (typeof document === "undefined") return;
  const target = pref === "system" ? "light dark" : pref;
  let meta = getMeta();
  if (!meta) {
    meta = document.createElement("meta");
    meta.name = "color-scheme";
    document.head.append(meta);
  }
  if (meta.content !== target) meta.content = target;
}

export class ThemeState {
  preference = $state<ThemePreference>("system");
  #systemDark = $state(false);
  resolved = $derived<ColorScheme>(
    this.preference === "system" ? (this.#systemDark ? "dark" : "light") : this.preference,
  );
  #cleanup: (() => void) | null = null;

  constructor() {
    if (typeof window === "undefined" || typeof document === "undefined") return;
    const mq =
      typeof window.matchMedia === "function"
        ? window.matchMedia("(prefers-color-scheme: dark)")
        : null;
    this.#systemDark = mq?.matches ?? false;
    const stored = parsePref(readStorage(STORAGE_KEY));
    this.preference = stored !== "system" ? stored : parsePref(getMeta()?.content);
    writeMeta(this.preference);

    const onMedia = (e: MediaQueryListEvent): void => {
      this.#systemDark = e.matches;
    };
    mq?.addEventListener("change", onMedia);
    const unsub = subscribeStorage(STORAGE_KEY, (v) => {
      this.preference = parsePref(v);
      writeMeta(this.preference);
    });
    this.#cleanup = () => {
      mq?.removeEventListener("change", onMedia);
      unsub();
    };
  }

  setPreference = (next: ThemePreference): void => {
    this.preference = next;
    writeStorage(STORAGE_KEY, next === "system" ? null : next);
    writeMeta(next);
  };

  toggle = (): void => {
    const target: ColorScheme = this.resolved === "dark" ? "light" : "dark";
    this.setPreference(target === (this.#systemDark ? "dark" : "light") ? "system" : target);
  };

  dispose = (): void => {
    this.#cleanup?.();
    this.#cleanup = null;
  };
}

export const theme = new ThemeState();
export const toggleTheme = (): void => theme.toggle();
