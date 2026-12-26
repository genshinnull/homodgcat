import catalog from "@/i18n/messages.json";
import { readStorage, subscribeStorage, writeStorage } from "@/lib/ui.svelte.ts";

export type UiLang = "en" | "zh-Hans";
type Leaf = Record<UiLang, string> | Record<UiLang, readonly string[]>;
type CatalogNode = Leaf | { readonly [key: string]: CatalogNode };
type ResolveCatalog<T> = T extends { readonly en: infer V; readonly "zh-Hans": unknown }
  ? V extends readonly string[]
    ? readonly string[]
    : string
  : { readonly [K in keyof T]: ResolveCatalog<T[K]> };
type MessageParams = Readonly<Record<string, string | number>>;

const verifiedCatalog = catalog satisfies CatalogNode;
export type Messages = ResolveCatalog<typeof verifiedCatalog>;
const isLeaf = (c: CatalogNode): c is Leaf =>
  Object.hasOwn(c, "en") &&
  Object.hasOwn(c, "zh-Hans") &&
  ((typeof c["en"] === "string" && typeof c["zh-Hans"] === "string") ||
    (Array.isArray(c["en"]) && Array.isArray(c["zh-Hans"])));
const project = (branch: Readonly<Record<string, CatalogNode>>, lang: UiLang): unknown =>
  Object.fromEntries(
    Object.entries(branch).map(([k, c]) => [k, isLeaf(c) ? c[lang] : project(c, lang)]),
  );
export const messages: Readonly<Record<UiLang, Messages>> = {
  en: project(verifiedCatalog, "en") as Messages,
  "zh-Hans": project(verifiedCatalog, "zh-Hans") as Messages,
};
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

class I18nState {
  lang = $state<UiLang>("en");
  t = $derived(messages[this.lang]);
  constructor() {
    if (typeof document === "undefined") return;
    this.#apply(parseLang(readStorage(STORAGE_KEY)));
    subscribeStorage(STORAGE_KEY, (v) => this.#apply(parseLang(v)));
  }
  #apply(next: UiLang): void {
    this.lang = next;
    if (typeof document !== "undefined" && document.documentElement.lang !== next)
      document.documentElement.lang = next;
  }
  num = (v: number) => numFmt[this.lang].format(v);
  fmt = formatMessage;
  count = (tpl: string, v: number, params?: MessageParams) =>
    formatMessage(tpl, { ...params, count: this.num(v) });
  setLang = (next: UiLang) => (this.#apply(next), writeStorage(STORAGE_KEY, next));
  toggle = () => this.setLang(this.lang === "en" ? "zh-Hans" : "en");
}
export const i18n = new I18nState();
export const toggleUiLang = () => i18n.toggle();
export const getMessages = (lang: UiLang = i18n.lang): Messages => messages[lang];
