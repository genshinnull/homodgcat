type ColorScheme = "light" | "dark";
type ThemePreference = "system" | ColorScheme;

const STORAGE_KEY = "color-scheme";
const DARK_MEDIA_QUERY = "(prefers-color-scheme: dark)";

function isBrowser(): boolean {
  return typeof window !== "undefined" && typeof document !== "undefined";
}

function parsePreference(value: string | null | undefined): ThemePreference {
  if (value === "light" || value === "dark") {
    return value;
  }
  return "system";
}

function readStoredPreference(): ThemePreference {
  if (!isBrowser()) {
    return "system";
  }
  try {
    return parsePreference(window.localStorage.getItem(STORAGE_KEY));
  } catch {
    return "system";
  }
}

function writeStoredPreference(preference: ThemePreference): boolean {
  if (!isBrowser()) {
    return false;
  }
  try {
    if (preference === "system") {
      window.localStorage.removeItem(STORAGE_KEY);
    } else {
      window.localStorage.setItem(STORAGE_KEY, preference);
    }
    return true;
  } catch {
    return false;
  }
}

function getMetaElement(): HTMLMetaElement | null {
  if (!isBrowser()) {
    return null;
  }
  return document.querySelector<HTMLMetaElement>('meta[name="color-scheme"]');
}

function readInitialPreference(): ThemePreference {
  if (!isBrowser()) {
    return "system";
  }
  const stored = readStoredPreference();
  if (stored !== "system") {
    return stored;
  }
  return parsePreference(getMetaElement()?.content);
}

function writeMetaContent(preference: ThemePreference): void {
  if (!isBrowser()) {
    return;
  }
  const target = preference === "system" ? "light dark" : preference;
  let meta = getMetaElement();
  if (!meta) {
    meta = document.createElement("meta");
    meta.name = "color-scheme";
    document.head.append(meta);
  }
  if (meta.content !== target) {
    meta.content = target;
  }
}

function getDarkMediaQuery(): MediaQueryList | null {
  if (!isBrowser() || typeof window.matchMedia !== "function") {
    return null;
  }
  return window.matchMedia(DARK_MEDIA_QUERY);
}

export class ThemeState {
  #preference = $state<ThemePreference>("system");
  #systemDark = $state<boolean>(false);
  #resolved = $derived<ColorScheme>(
    this.#preference === "system" ? (this.#systemDark ? "dark" : "light") : this.#preference,
  );
  #cleanup: (() => void) | null = null;

  constructor() {
    if (!isBrowser()) {
      return;
    }

    const mediaQuery = getDarkMediaQuery();
    this.#systemDark = mediaQuery?.matches ?? false;
    this.#preference = readInitialPreference();
    writeMetaContent(this.#preference);

    const handleMediaChange = (event: MediaQueryListEvent): void => {
      this.#systemDark = event.matches;
    };

    const handleStorage = (event: StorageEvent): void => {
      if (event.key !== null && event.key !== STORAGE_KEY) {
        return;
      }
      const next: ThemePreference = event.key === null ? "system" : parsePreference(event.newValue);
      this.#preference = next;
      writeMetaContent(next);
    };

    mediaQuery?.addEventListener("change", handleMediaChange);
    window.addEventListener("storage", handleStorage);

    this.#cleanup = () => {
      mediaQuery?.removeEventListener("change", handleMediaChange);
      window.removeEventListener("storage", handleStorage);
    };
  }

  get preference(): ThemePreference {
    return this.#preference;
  }

  get resolved(): ColorScheme {
    return this.#resolved;
  }

  setPreference = (next: ThemePreference): void => {
    this.#preference = next;
    writeStoredPreference(next);
    writeMetaContent(next);
  };

  toggle = (): void => {
    const target: ColorScheme = this.#resolved === "dark" ? "light" : "dark";
    const systemScheme: ColorScheme = this.#systemDark ? "dark" : "light";
    if (target === systemScheme) {
      this.setPreference("system");
    } else {
      this.setPreference(target);
    }
  };

  dispose = (): void => {
    this.#cleanup?.();
    this.#cleanup = null;
  };
}

export const theme = new ThemeState();

export function toggleTheme(): void {
  theme.toggle();
}
