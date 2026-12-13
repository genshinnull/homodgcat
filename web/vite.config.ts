import path from "node:path";

import { svelte } from "@sveltejs/vite-plugin-svelte";
import tailwindcss from "@tailwindcss/vite";
import litestar from "litestar-vite-plugin";
import { defineConfig } from "vite";

export default defineConfig({
  clearScreen: false,
  server: {
    port: Number(process.env.VITE_PORT || "5173"),
    ws: {
      host: "localhost",
    },
  },
  plugins: [
    tailwindcss(),
    svelte(),
    !process.env.VITEST &&
      litestar({
        input: ["src/main.ts"],
        types: false,
      }),
  ].filter(Boolean),
  resolve: {
    alias: {
      "@": path.resolve(import.meta.dirname, "./src"),
    },
  },
  build: {
    sourcemap: "hidden",
    rolldownOptions: {
      output: {
        entryFileNames: "assets/[name]-[hash].js",
        chunkFileNames: "assets/[name]-[hash].js",
        assetFileNames: "assets/[name]-[hash][extname]",
      },
    },
  },
});
