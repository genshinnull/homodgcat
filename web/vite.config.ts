import fs from "node:fs";
import path from "node:path";

import { svelte } from "@sveltejs/vite-plugin-svelte";
import tailwindcss from "@tailwindcss/vite";
import litestar from "litestar-vite-plugin";
import { defineConfig } from "vite";

function readBridgeConfig(): Record<string, unknown> {
  const configPath =
    process.env.LITESTAR_VITE_CONFIG_PATH || path.resolve(import.meta.dirname, ".litestar.json");
  try {
    const raw = JSON.parse(fs.readFileSync(configPath, "utf8")) as unknown;
    return typeof raw === "object" && raw !== null ? (raw as Record<string, unknown>) : {};
  } catch {
    return {};
  }
}

const bridgeConfig = readBridgeConfig();
const fallbackLitestarPaths = {
  ...(typeof bridgeConfig.bundleDir === "string" && bridgeConfig.bundleDir
    ? {}
    : { bundleDir: "dist" }),
  ...(typeof bridgeConfig.staticDir === "string" && bridgeConfig.staticDir
    ? {}
    : { staticDir: "public" }),
  ...(typeof bridgeConfig.assetUrl === "string" && bridgeConfig.assetUrl
    ? {}
    : { assetUrl: "/static/" }),
};

export default defineConfig({
  clearScreen: false,
  plugins: [
    tailwindcss(),
    svelte(),
    !process.env.VITEST &&
      litestar({
        input: ["src/main.ts"],
        types: false,
        ...fallbackLitestarPaths,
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
        codeSplitting: {
          groups: [
            {
              name: "icons",
              test: /[\\/]node_modules[\\/](?:@lucide[\\/]svelte|lucide-svelte)[\\/]/,
              includeDependenciesRecursively: false,
            },
          ],
        },
      },
    },
  },
});
