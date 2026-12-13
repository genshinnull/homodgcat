import { createInertiaApp } from "@inertiajs/svelte";
import { type Component, mount } from "svelte";

import "./app.css";

const pages = import.meta.glob<{ default: Component }>("./pages/**/*.svelte");

createInertiaApp({
  resolve: async (name) => {
    const loader = pages[`./pages/${name}.svelte`];
    if (!loader) {
      throw new Error(`Page not found: ${name}`);
    }
    return loader();
  },
  setup({ el, App, props }) {
    if (!el) {
      throw new Error("Inertia mount element not found");
    }
    mount(App, {
      target: el,
      props,
    });
  },
});
