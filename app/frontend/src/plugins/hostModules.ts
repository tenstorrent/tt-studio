// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

/**
 * The modules TT-Studio shares with plugin pages, and where their shims live.
 *
 * A plugin page is an ES module built with these specifiers left external. The
 * browser resolves them through the import map in index.html to the shim files
 * below, and each shim re-exports the host's own instance from
 * `window.__TT_STUDIO_HOST__.modules`. That way a plugin's hooks and contexts are
 * the host's (one React, one router), which is what lets a plugin page render
 * inside the host tree.
 *
 * The data lives in hostModules.json so plugin-host.vite.ts can read the same
 * lists when it generates the shims and the import map.
 */

import data from "./hostModules.json";

/** The plugin API version this host implements (semver). */
export const HOST_API_VERSION: string = data.hostApiVersion;

/** Import specifier -> served shim path. */
export const SHARED_MODULES: Record<string, string> = data.sharedModules;

/**
 * Named exports of `@tt-studio/plugin-sdk` (src/plugins/sdk.ts). A dev-only
 * check in src/plugins/host.ts warns when the two drift.
 */
export const SDK_EXPORTS: readonly string[] = data.sdkExports;
