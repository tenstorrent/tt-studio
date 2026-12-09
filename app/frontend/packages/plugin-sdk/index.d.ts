// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

/**
 * @tt-studio/plugin-sdk: the API TT-Studio gives plugin pages.
 *
 * At runtime this module is provided by the TT-Studio host (the import map
 * resolves "@tt-studio/plugin-sdk" to /host/plugin-sdk.js). Build plugins with
 * it marked external; the Vite preset in "@tt-studio/plugin-sdk/vite" does that.
 *
 * Must match app/frontend/src/plugins/sdk.ts.
 */

import type { ComponentType, ReactNode } from "react";

/** fetch()'s options argument. */
type FetchInit = Parameters<typeof fetch>[1];

/** The plugin API version the running host implements (semver). */
export declare const HOST_API_VERSION: string;

export type PluginPageKind = "module" | "iframe";
export type PluginNav = "sidebar" | "demo" | "none";
export type PluginSettingType = "string" | "int" | "float" | "bool" | "secret";
export type PluginSettingValue = string | number | boolean | null;

export interface PluginPageInfo {
  id: string;
  route: string;
  title: string;
  icon_url: string | null;
  kind: PluginPageKind;
  entry_url: string;
  nav: PluginNav;
  model_types: string[];
}

export interface PluginInfo {
  id: string;
  name: string;
  version: string;
  description: string;
  homepage: string | null;
  host_api: string;
  status: "loaded" | "error";
  error: string | null;
  has_backend: boolean;
  pages: PluginPageInfo[];
  settings: {
    key: string;
    type: PluginSettingType;
    label: string;
    default: PluginSettingValue;
  }[];
  services: {
    id: string;
    status: "starting" | "running" | "error" | "stopped";
    message: string | null;
  }[];
}

/** Props a plugin page's default export receives. */
export interface PluginPageProps {
  plugin: PluginInfo;
  page: PluginPageInfo;
}

/** A plugin page module's default export. */
export type PluginPageComponent = ComponentType<PluginPageProps>;

export interface DeployedModel {
  /** Deployment (container) id; pass it to proxyFetch. */
  id: string;
  modelName: string;
  hfModelId?: string;
}

/**
 * The page's plugin, with fetch helpers bound to it:
 * - pluginFetch(path) → the plugin's backend, /plugins-api/<id>/api/<path>
 * - serviceFetch(serviceId, path) → a plugin service, /plugins-api/<id>/svc/<serviceId>/<path>
 */
export declare function usePlugin(): {
  plugin: PluginInfo;
  page: PluginPageInfo;
  pluginFetch(path: string, init?: FetchInit): Promise<Response>;
  serviceFetch(
    serviceId: string,
    path: string,
    init?: FetchInit
  ): Promise<Response>;
  /** URLs for <img src>, downloads etc.: same routes as the fetch helpers. */
  pluginUrl(path: string): string;
  serviceUrl(serviceId: string, path: string): string;
  /** A static file in the plugin's directory, /plugins-api/<id>/assets/<path>. */
  assetUrl(path: string): string;
};

/**
 * Healthy deployments of the given model type(s), matched on the backend's
 * model_type string. Model types are defined by TT-Studio's model path, never
 * by plugins. The deployment the page was opened for is selected first.
 */
export declare function useDeployedModels(modelType: string | string[]): {
  models: DeployedModel[];
  selected: DeployedModel | null;
  setSelectedId(id: string | null): void;
  isLoading: boolean;
};

/** The plugin's settings, and save() to PATCH changed values. */
export declare function usePluginSettings(): {
  values: Record<string, PluginSettingValue>;
  /** Secret keys that have a value; secret values are never sent to the page. */
  secretsSet: string[];
  isLoading: boolean;
  error: unknown;
  save(values: Record<string, PluginSettingValue>): Promise<{
    values: Record<string, PluginSettingValue>;
    secrets_set: string[];
  }>;
};

/** theme: the user's choice; resolved: what's on screen. */
export declare function useTheme(): {
  theme: "system" | "light" | "dark";
  resolved: "light" | "dark";
};

/** The standard "pick a deployed model" bar used at the top of demo pages. */
export declare const ModelToolbar: ComponentType<{
  label?: string;
  models: DeployedModel[];
  isLoading: boolean;
  value: string | null;
  onChange(id: string): void;
  emptyText: string;
  disabled?: boolean;
}>;

export interface ToastHandle {
  update(options: Partial<ToastOptions>): void;
  remove(): void;
}
export interface ToastOptions {
  content: ReactNode;
  variant?: "default" | "loading" | "success" | "warning" | "danger";
  /** ms, or false to keep it open */
  timeout?: number | false;
}
/** Show a toast. */
export declare function toast(options: ToastOptions): ToastHandle;

/** fetch() a deployed model through TT-Studio's deployment proxy. */
export declare function proxyFetch(
  deployId: string,
  path: string,
  init?: FetchInit
): Promise<Response>;

/** fetch() a plugin's backend routes, by plugin id. Prefer usePlugin().pluginFetch. */
export declare function pluginFetch(
  pluginId: string,
  path: string,
  init?: FetchInit
): Promise<Response>;

/** fetch() a plugin's service, by plugin id. Prefer usePlugin().serviceFetch. */
export declare function serviceFetch(
  pluginId: string,
  serviceId: string,
  path: string,
  init?: FetchInit
): Promise<Response>;

/** URL of a path on a deployed model, through TT-Studio's deployment proxy. */
export declare function proxyUrl(deployId: string, path: string): string;
/** URL of a plugin's backend route, by plugin id. Prefer usePlugin().pluginUrl. */
export declare function pluginUrl(pluginId: string, path: string): string;
/** URL of a path on a plugin's service, by plugin id. Prefer usePlugin().serviceUrl. */
export declare function serviceUrl(pluginId: string, serviceId: string, path: string): string;
/** URL of a static file in a plugin's directory, by plugin id. Prefer usePlugin().assetUrl. */
export declare function assetUrl(pluginId: string, path: string): string;

/**
 * Inject a stylesheet while the component is mounted (removed with the last user). Plugin code can't use the
 * host's Tailwind classes, so ship your own CSS: `import css from "./styles.css?inline"; useStyles(css);`
 * and use the --vesper-* CSS variables (see README) to follow light/dark themes.
 */
export declare function useStyles(css: string): void;
