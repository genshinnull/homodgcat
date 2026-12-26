import catalog from "@/i18n/messages.json";
import { readStorage, subscribeStorage, writeStorage } from "@/lib/ui.svelte.ts";

export type UiLang = "en" | "zh-Hans";

type Leaf =
  | { readonly en: string; readonly "zh-Hans": string }
  | { readonly en: readonly string[]; readonly "zh-Hans": readonly string[] };
type CatalogNode = Leaf | { readonly [key: string]: CatalogNode };
type ResolveCatalog<T> = T extends { readonly en: infer V; readonly "zh-Hans": unknown }
  ? V extends readonly string[]
    ? readonly string[]
    : string
  : { readonly [K in keyof T]: ResolveCatalog<T[K]> };
type MessageParams = Readonly<Record<string, string | number>>;

const verifiedCatalog = catalog satisfies CatalogNode;
export type Messages = ResolveCatalog<typeof verifiedCatalog>;

function projectBranch(branch: Readonly<Record<string, CatalogNode>>, lang: UiLang): unknown {
  const out: Record<string, unknown> = {};
  for (const [key, child] of Object.entries(branch)) {
    const isLeaf =
      Object.hasOwn(child, "en") &&
      Object.hasOwn(child, "zh-Hans") &&
      ((typeof child["en"] === "string" && typeof child["zh-Hans"] === "string") ||
        (Array.isArray(child["en"]) && Array.isArray(child["zh-Hans"])));
    out[key] = isLeaf
      ? (child as Leaf)[lang]
      : projectBranch(child as Readonly<Record<string, CatalogNode>>, lang);
  }
  return out;
}

export const messages: Readonly<Record<UiLang, Messages>> = {
  en: projectBranch(verifiedCatalog, "en") as Messages,
  "zh-Hans": projectBranch(verifiedCatalog, "zh-Hans") as Messages,
};

const numberFormatters: Readonly<Record<UiLang, Intl.NumberFormat>> = {
  en: new Intl.NumberFormat("en"),
  "zh-Hans": new Intl.NumberFormat("zh-Hans"),
};

const STORAGE_KEY = "ui-lang";
const MESSAGE_TOKEN_RE = /\{([a-zA-Z0-9_]+)\}/g;

export const formatMessage = (template: string, params?: MessageParams): string =>
  params
    ? template.replace(MESSAGE_TOKEN_RE, (m, k: string) =>
        Object.hasOwn(params, k) && params[k] !== undefined ? String(params[k]) : m,
      )
    : template;

const parseUiLang = (v: string | null | undefined): UiLang | null =>
  v === "en" || v === "zh-Hans" ? v : null;

const detectNavigatorLang = (): UiLang =>
  typeof navigator !== "undefined" &&
  typeof navigator.language === "string" &&
  navigator.language.toLowerCase().startsWith("zh")
    ? "zh-Hans"
    : "en";

const syncDocumentLang = (lang: UiLang): void => {
  if (typeof document !== "undefined" && document.documentElement.lang !== lang) {
    document.documentElement.lang = lang;
  }
};

class I18nState {
  lang = $state<UiLang>("en");
  t = $derived(messages[this.lang]);

  constructor() {
    if (typeof document === "undefined") return;
    this.lang = parseUiLang(readStorage(STORAGE_KEY)) ?? detectNavigatorLang();
    syncDocumentLang(this.lang);
    subscribeStorage(STORAGE_KEY, (value) => {
      this.lang = parseUiLang(value) ?? detectNavigatorLang();
      syncDocumentLang(this.lang);
    });
  }

  num = (value: number): string => numberFormatters[this.lang].format(value);
  fmt = (template: string, params?: MessageParams): string => formatMessage(template, params);
  count = (template: string, value: number, params?: MessageParams): string =>
    formatMessage(template, { ...params, count: this.num(value) });
  setLang = (next: UiLang): void => {
    this.lang = next;
    writeStorage(STORAGE_KEY, next);
    syncDocumentLang(next);
  };
  toggle = (): void => this.setLang(this.lang === "en" ? "zh-Hans" : "en");
}

export const i18n = new I18nState();
export const getUiLang = (): UiLang => i18n.lang;
export const toggleUiLang = (): void => i18n.toggle();
export const getMessages = (lang: UiLang = i18n.lang): Messages => messages[lang];
