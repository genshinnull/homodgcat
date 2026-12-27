import type enCatalog from "@/i18n/en.json";
import { readStorage, subscribeStorage, writeStorage } from "@/lib/ui.svelte.ts";

export type UiLang = "en" | "zh-Hans";
export type Messages = typeof enCatalog;
type MessageParams = Readonly<Record<string, string | number>>;

const loaders: Readonly<Record<UiLang, () => Promise<{ default: Messages }>>> = {
  en: () => import("@/i18n/en.json"),
  "zh-Hans": () => import("@/i18n/zh-Hans.json"),
};
const catalogCache: Partial<Record<UiLang, Messages>> = {};
const pendingLoads: Partial<Record<UiLang, Promise<Messages>>> = {};
const numFmt: Readonly<Record<UiLang, Intl.NumberFormat>> = {
  en: new Intl.NumberFormat("en"),
  "zh-Hans": new Intl.NumberFormat("zh-Hans"),
};
const STORAGE_KEY = "ui-lang";

export const formatMessage = (tpl: string, params?: MessageParams) =>
  params
    ? tpl.replace(/\{([a-zA-Z0-9_]+)\}/g, (m, k: string) =>
        Object.hasOwn(params, k) && params[k] !== undefined ? String(params[k]) : m,
      )
    : tpl;
const parseLang = (v?: string | null): UiLang =>
  v === "en" || v === "zh-Hans"
    ? v
    : typeof navigator !== "undefined" && navigator.language?.toLowerCase().startsWith("zh")
      ? "zh-Hans"
      : "en";

export async function loadMessages(lang: UiLang): Promise<Messages> {
  const cached = catalogCache[lang];
  if (cached) return cached;
  const inflight = pendingLoads[lang];
  if (inflight) return inflight;
  const req = loaders[lang]()
    .then((mod) => (catalogCache[lang] = mod.default))
    .finally(() => {
      if (pendingLoads[lang] === req) delete pendingLoads[lang];
    });
  pendingLoads[lang] = req;
  return req;
}

class I18nState {
  lang = $state<UiLang>("en");
  #catalog = $state.raw<Messages | null>(null);
  #seq = 0;
  #subscribed = false;

  get t(): Messages {
    if (!this.#catalog) throw new Error("i18n catalog not initialized; await initI18n() first");
    return this.#catalog;
  }
  #apply(next: UiLang, catalog: Messages): void {
    this.lang = next;
    this.#catalog = catalog;
    if (typeof document !== "undefined" && document.documentElement.lang !== next)
      document.documentElement.lang = next;
  }
  async #loadAndApply(next: UiLang, persist: boolean): Promise<Messages> {
    const seq = ++this.#seq;
    const loaded = await loadMessages(next);
    if (seq === this.#seq) {
      this.#apply(next, loaded);
      if (persist) writeStorage(STORAGE_KEY, next);
    }
    return loaded;
  }
  init = async (override?: UiLang): Promise<Messages> => {
    if (!this.#subscribed && typeof document !== "undefined") {
      this.#subscribed = true;
      subscribeStorage(STORAGE_KEY, (v) => void this.#loadAndApply(parseLang(v), false));
    }
    const target =
      override ?? (typeof document === "undefined" ? "en" : parseLang(readStorage(STORAGE_KEY)));
    if (this.#catalog && this.lang === target) return this.#catalog;
    return this.#loadAndApply(target, false);
  };
  num = (v: number) => numFmt[this.lang].format(v);
  fmt = formatMessage;
  count = (tpl: string, v: number, params?: MessageParams) =>
    formatMessage(tpl, { ...params, count: this.num(v) });
  setLang = (next: UiLang): Promise<Messages> => this.#loadAndApply(next, true);
  toggle = (): Promise<Messages> => this.setLang(this.lang === "en" ? "zh-Hans" : "en");
}
export const i18n = new I18nState();
export const initI18n = (lang?: UiLang) => i18n.init(lang);
export const toggleUiLang = () => i18n.toggle();
export function getMessages(lang: UiLang = i18n.lang): Messages {
  const catalog = catalogCache[lang];
  if (!catalog) throw new Error(`i18n catalog not loaded for ${lang}; await loadMessages() first`);
  return catalog;
}
