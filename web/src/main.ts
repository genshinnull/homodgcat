import { createInertiaApp } from "@inertiajs/svelte";
import { type Component, mount } from "svelte";

import { initI18n } from "@/lib/i18n.svelte.ts";

import "./app.css";

const pages = import.meta.glob<{ default: Component }>("./pages/**/*.svelte");
const i18nReady = initI18n();

createInertiaApp({
  resolve: async (name) => {
    const loader = pages[`./pages/${name}.svelte`];
    if (!loader) throw new Error(`Page not found: ${name}`);
    const [page] = await Promise.all([loader(), i18nReady]);
    return page;
  },
  setup({ el, App, props }) {
    if (!el) throw new Error("Inertia mount element not found");
    mount(App, { target: el, props });
  },
});
