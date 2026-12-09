// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

// Fallback for tooling that resolves the package directly (tests, editors).
// Inside TT-Studio the import map serves /host/plugin-sdk.js instead, and
// plugin builds keep this module external, so this file is never bundled.
const host = typeof window !== "undefined" ? window.__TT_STUDIO_HOST__ : undefined;
const sdk = host?.modules?.["@tt-studio/plugin-sdk"];

function missing(name) {
  return () => {
    throw new Error(
      `@tt-studio/plugin-sdk: ${name} is only available inside TT-Studio`
    );
  };
}

export const HOST_API_VERSION = sdk?.HOST_API_VERSION ?? "0.0.0";
export const usePlugin = sdk?.usePlugin ?? missing("usePlugin");
export const useDeployedModels =
  sdk?.useDeployedModels ?? missing("useDeployedModels");
export const usePluginSettings =
  sdk?.usePluginSettings ?? missing("usePluginSettings");
export const useTheme = sdk?.useTheme ?? missing("useTheme");
export const ModelToolbar = sdk?.ModelToolbar ?? missing("ModelToolbar");
export const toast = sdk?.toast ?? missing("toast");
export const proxyFetch = sdk?.proxyFetch ?? missing("proxyFetch");
export const pluginFetch = sdk?.pluginFetch ?? missing("pluginFetch");
export const serviceFetch = sdk?.serviceFetch ?? missing("serviceFetch");
export const proxyUrl = sdk?.proxyUrl ?? missing("proxyUrl");
export const pluginUrl = sdk?.pluginUrl ?? missing("pluginUrl");
export const serviceUrl = sdk?.serviceUrl ?? missing("serviceUrl");
export const assetUrl = sdk?.assetUrl ?? missing("assetUrl");
export const useStyles = sdk?.useStyles ?? missing("useStyles");
