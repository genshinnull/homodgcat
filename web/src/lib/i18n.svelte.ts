import catalog from "@/i18n/messages.json";

export type UiLang = "en" | "zh-Hans";

type StringLeaf = {
  readonly en: string;
  readonly "zh-Hans": string;
};

type StringListLeaf = {
  readonly en: readonly string[];
  readonly "zh-Hans": readonly string[];
};

type CatalogLeaf = StringLeaf | StringListLeaf;

type CatalogBranch = {
  readonly [key: string]: CatalogNode;
};

type CatalogNode = CatalogLeaf | CatalogBranch;

type ResolveCatalog<T> = T extends StringLeaf
  ? string
  : T extends StringListLeaf
    ? readonly string[]
    : { readonly [K in keyof T]: ResolveCatalog<T[K]> };

type ResolvedBranch = {
  readonly [key: string]: ResolvedNode;
};

type ResolvedNode = string | readonly string[] | ResolvedBranch;

const verifiedCatalog = catalog satisfies CatalogNode;

export type Messages = ResolveCatalog<typeof verifiedCatalog>;
type MessageParams = Readonly<Record<string, string | number>>;

function isCatalogLeaf(node: CatalogNode): node is CatalogLeaf {
  if (!Object.hasOwn(node, "en") || !Object.hasOwn(node, "zh-Hans")) {
    return false;
  }
  const enValue = node["en"];
  const zhValue = node["zh-Hans"];
  return (
    (typeof enValue === "string" && typeof zhValue === "string") ||
    (Array.isArray(enValue) && Array.isArray(zhValue))
  );
}

function projectBranch(branch: CatalogBranch, lang: UiLang): ResolvedBranch {
  const out: Record<string, ResolvedNode> = {};
  for (const [key, child] of Object.entries(branch)) {
    out[key] = isCatalogLeaf(child) ? child[lang] : projectBranch(child, lang);
  }
  return out;
}

export const messages: Readonly<Record<UiLang, Messages>> = {
  en: projectBranch(verifiedCatalog, "en") as Messages,
  "zh-Hans": projectBranch(verifiedCatalog, "zh-Hans") as Messages,
};

const STORAGE_KEY = "ui-lang";
const MESSAGE_TOKEN_RE = /\{([a-zA-Z0-9_]+)\}/g;

export function formatMessage(template: string, params?: MessageParams): string {
  if (!params) {
    return template;
  }
  return template.replace(MESSAGE_TOKEN_RE, (match: string, key: string): string => {
    if (!Object.hasOwn(params, key)) {
      return match;
    }
    const value = params[key];
    return value === undefined ? match : String(value);
  });
}

function isBrowser(): boolean {
  return typeof window !== "undefined" && typeof document !== "undefined";
}

function parseUiLang(value: string | null | undefined): UiLang | null {
  if (value === "en" || value === "zh-Hans") {
    return value;
  }
  return null;
}

function detectNavigatorLang(): UiLang {
  if (typeof navigator === "undefined" || typeof navigator.language !== "string") {
    return "en";
  }
  return navigator.language.toLowerCase().startsWith("zh") ? "zh-Hans" : "en";
}

function readInitialUiLang(): UiLang {
  if (!isBrowser()) {
    return "en";
  }
  try {
    const stored = parseUiLang(window.localStorage.getItem(STORAGE_KEY));
    if (stored !== null) {
      return stored;
    }
  } catch {
    return detectNavigatorLang();
  }
  return detectNavigatorLang();
}

function writeStoredUiLang(lang: UiLang): boolean {
  if (!isBrowser()) {
    return false;
  }
  try {
    window.localStorage.setItem(STORAGE_KEY, lang);
    return true;
  } catch {
    return false;
  }
}

function syncDocumentLang(lang: UiLang): void {
  if (isBrowser() && document.documentElement.lang !== lang) {
    document.documentElement.lang = lang;
  }
}

class I18nState {
  #lang = $state<UiLang>("en");

  constructor() {
    if (!isBrowser()) {
      return;
    }

    this.#lang = readInitialUiLang();
    syncDocumentLang(this.#lang);

    const handleStorage = (event: StorageEvent): void => {
      if (event.key !== null && event.key !== STORAGE_KEY) {
        return;
      }
      const next: UiLang =
        event.key === null
          ? detectNavigatorLang()
          : (parseUiLang(event.newValue) ?? detectNavigatorLang());
      this.#lang = next;
      syncDocumentLang(next);
    };

    window.addEventListener("storage", handleStorage);
  }

  get lang(): UiLang {
    return this.#lang;
  }

  setLang = (next: UiLang): void => {
    this.#lang = next;
    writeStoredUiLang(next);
    syncDocumentLang(next);
  };

  toggle = (): void => {
    this.setLang(this.#lang === "en" ? "zh-Hans" : "en");
  };
}

export const i18n = new I18nState();

export function getUiLang(): UiLang {
  return i18n.lang;
}

export function toggleUiLang(): void {
  i18n.toggle();
}

export function getMessages(lang: UiLang = i18n.lang): Messages {
  return messages[lang];
}
