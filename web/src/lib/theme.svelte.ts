import { readStorage, subscribeStorage, writeStorage } from "@/lib/ui.svelte.ts";

type ColorScheme = "light" | "dark";
type ThemePreference = "system" | ColorScheme;
const STORAGE_KEY = "color-scheme";
const parsePref = (v?: string | null): ThemePreference =>
  v === "light" || v === "dark" ? v : "system";
const getMeta = () =>
  typeof document === "undefined"
    ? null
    : document.querySelector<HTMLMetaElement>('meta[name="color-scheme"]');
function writeMeta(pref: ThemePreference): void {
  if (typeof document === "undefined") return;
  const target = pref === "system" ? "light dark" : pref;
  const meta = getMeta() ?? Object.assign(document.createElement("meta"), { name: "color-scheme" });
  if (!meta.parentNode) document.head.append(meta);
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
    writeMeta((this.preference = stored !== "system" ? stored : parsePref(getMeta()?.content)));
    const onMedia = (e: MediaQueryListEvent) => (this.#systemDark = e.matches);
    mq?.addEventListener("change", onMedia);
    const unsub = subscribeStorage(STORAGE_KEY, (v) => writeMeta((this.preference = parsePref(v))));
    this.#cleanup = () => (mq?.removeEventListener("change", onMedia), unsub());
  }
  setPreference = (next: ThemePreference): void => {
    this.preference = next;
    writeStorage(STORAGE_KEY, next === "system" ? null : next);
    writeMeta(next);
  };
  toggle = () => {
    const target: ColorScheme = this.resolved === "dark" ? "light" : "dark";
    this.setPreference(target === (this.#systemDark ? "dark" : "light") ? "system" : target);
  };
  dispose = () => (this.#cleanup?.(), (this.#cleanup = null));
}
export const theme = new ThemeState();
export const toggleTheme = () => theme.toggle();
