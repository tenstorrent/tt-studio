// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

/**
 * Publishes the host's shared module instances for plugin pages. Must run
 * before any plugin module is imported (main.tsx calls it before mounting).
 * See hostModules.ts for how the shims and import map use this.
 */

import * as React from "react";
import * as ReactDOM from "react-dom";
import * as ReactDOMClient from "react-dom/client";
import * as jsxRuntime from "react/jsx-runtime";
import * as ReactRouterDOM from "react-router-dom";
import * as sdk from "./sdk";
import { HOST_API_VERSION, SDK_EXPORTS, SHARED_MODULES } from "./hostModules";

export interface TTStudioHost {
  hostApi: string;
  modules: Record<string, unknown>;
}

declare global {
  interface Window {
    __TT_STUDIO_HOST__?: TTStudioHost;
  }
}

export function installPluginHost(): void {
  const modules: Record<string, unknown> = {
    react: React,
    "react/jsx-runtime": jsxRuntime,
    "react-dom": ReactDOM,
    "react-dom/client": ReactDOMClient,
    "react-router-dom": ReactRouterDOM,
    "@tt-studio/plugin-sdk": sdk,
  };
  window.__TT_STUDIO_HOST__ = { hostApi: HOST_API_VERSION, modules };

  if (import.meta.env.DEV) {
    const missing = Object.keys(SHARED_MODULES).filter((s) => !(s in modules));
    const sdkNames = Object.keys(sdk).sort();
    const listed = [...SDK_EXPORTS].sort();
    if (missing.length || sdkNames.join() !== listed.join()) {
      console.warn("Plugin host exports drifted from hostModules.ts", {
        missing,
        sdkNames,
        listed,
      });
    }
  }
}
