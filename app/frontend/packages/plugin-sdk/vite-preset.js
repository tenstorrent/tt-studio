// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

/**
 * Vite config for building a TT-Studio plugin page: one ES module whose default
 * export is the page component, with the modules TT-Studio shares (React, the
 * router, this SDK) left as bare imports for the host's import map to resolve.
 *
 *   // vite.config.js
 *   import { defineConfig } from "vite";
 *   import { ttStudioPluginPreset } from "@tt-studio/plugin-sdk/vite";
 *   export default defineConfig(ttStudioPluginPreset());
 */

/** Specifiers the host provides; never bundle these. */
export const SHARED_MODULES = [
  "react",
  "react/jsx-runtime",
  "react-dom",
  "react-dom/client",
  "react-router-dom",
  "@tt-studio/plugin-sdk",
];

/**
 * @param {{ entry?: string, outDir?: string, fileName?: string }} [options]
 * @returns {import("vite").UserConfig}
 */
export function ttStudioPluginPreset(options = {}) {
  const {
    entry = "src/index.tsx",
    outDir = "dist",
    fileName = "index.js",
  } = options;
  return {
    // Vite skips minification for ES library builds; plugins are downloaded by every browser, so minify here.
    plugins: [minifyChunks()],
    // React's production build checks process.env.NODE_ENV
    define: { "process.env.NODE_ENV": JSON.stringify("production") },
    esbuild: { jsx: "automatic" },
    build: {
      outDir,
      emptyOutDir: true,
      // plugins run in the same browsers TT-Studio supports (import maps)
      target: "es2022",
      lib: {
        entry,
        formats: ["es"],
        fileName: () => fileName,
      },
      rollupOptions: {
        external: (id) =>
          SHARED_MODULES.includes(id) ||
          SHARED_MODULES.some((m) => id.startsWith(`${m}/`)),
      },
    },
  };
}

/** Minify each output chunk with esbuild (bundled with Vite), keeping it an ES module. */
function minifyChunks() {
  return {
    name: "tt-studio-plugin-minify",
    apply: "build",
    async renderChunk(code) {
      const { transform } = await import("esbuild");
      const result = await transform(code, {
        minify: true,
        format: "esm",
        target: "es2022",
        legalComments: "eof",
      });
      return { code: result.code, map: null };
    },
  };
}
