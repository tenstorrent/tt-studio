// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

/** Shapes of the backend's runtime plugin manifest (GET /plugins-api/). */

export type PluginPageKind = "module" | "iframe";
export type PluginNav = "sidebar" | "demo" | "none";
export type PluginSettingType = "string" | "int" | "float" | "bool" | "secret";
export type PluginServiceStatus = "starting" | "running" | "error" | "stopped";

export interface PluginPageInfo {
  id: string;
  route: string;
  title: string;
  icon_url: string | null;
  kind: PluginPageKind;
  /** Absolute URL: the module to import, or the iframe source. */
  entry_url: string;
  nav: PluginNav;
  /** Deployed model types this page works with (types are defined by core). */
  model_types: string[];
}

export interface PluginSettingInfo {
  key: string;
  type: PluginSettingType;
  label: string;
  default: string | number | boolean | null;
  description?: string | null;
}

export interface PluginServiceInfo {
  id: string;
  status: PluginServiceStatus;
  message: string | null;
}

/** loaded = enabled and running; changed = plugin.toml changed since it was enabled (not loaded). */
export type PluginStatus = "loaded" | "error" | "disabled" | "changed";

/** What a plugin adds, for summaries. */
export interface PluginContributions {
  pages: number;
  services: number;
  backend: boolean;
  settings: number;
  models: number;
}

export type PluginModelInstallStatus =
  | "installed"
  | "failed"
  | "not_installed"
  | "skipped";

/** A running deployment of a model a plugin uses. */
export interface PluginModelDeployment {
  deploy_id: string;
  model_name: string | null;
  status: string | null;
}

/**
 * A model a plugin uses: a tt-model-manager bundle (Hugging Face repo) that the
 * plugin's install steps pull. Plugins never deploy models; deploying stays in
 * TT-Studio's Deployments page.
 */
export interface PluginModelInfo {
  id: string;
  repo: string;
  model_type: string | null;
  required: boolean;
  description: string;
  size_hint: string | null;
  /** on_enable: pulled by `plugin enable`; manual: not pulled automatically (e.g. not published yet). */
  pull?: "on_enable" | "manual";
  install?: {
    status: PluginModelInstallStatus;
    detail: string | null;
    /** ISO timestamp of the last install attempt */
    at: string | null;
  };
  deployments?: PluginModelDeployment[];
}

/** Host-side commands for managing a plugin (they run on the TT-Studio host, not in the browser). */
export interface PluginCommands {
  enable?: string;
  disable?: string;
  remove?: string;
  pull_models?: string;
}

export interface PluginInfo {
  id: string;
  name: string;
  version: string | null;
  description: string;
  homepage: string | null;
  host_api: string | null;
  status: PluginStatus;
  error: string | null;
  has_backend: boolean;
  pages: PluginPageInfo[];
  settings: PluginSettingInfo[];
  services: PluginServiceInfo[];
  // Management metadata. Optional: older backends don't send it.
  publisher?: string | null;
  tags?: string[];
  license?: string | null;
  icon_url?: string | null;
  enabled?: boolean;
  enabled_at?: string | null;
  contributes?: PluginContributions;
  permissions?: string[];
  models?: PluginModelInfo[];
  commands?: PluginCommands;
}

/** A plugin offered in the marketplace (GET /plugins-api/catalog/). */
export interface PluginCatalogEntry {
  id: string;
  name: string;
  publisher: string | null;
  version: string | null;
  description: string;
  tags: string[];
  /** A generic icon name (cube, sparkles, music, chart, tag, wand, …) used when there's no icon_url. */
  icon: string | null;
  icon_url: string | null;
  verified: boolean;
  /** false: listed but not installable yet ("Coming soon"). */
  available: boolean;
  installed: boolean;
  enabled: boolean;
  source: { type: "path" | "git"; location: string } | null;
  contributes: PluginContributions;
  permissions: string[];
  models: PluginModelInfo[];
  install_commands: string[];
}

export interface PluginCatalogResponse {
  items: PluginCatalogEntry[];
}

export interface PluginManifestResponse {
  host_api: string;
  plugins: PluginInfo[];
}

export type PluginSettingValue = string | number | boolean | null;

export interface PluginSettingsResponse {
  values: Record<string, PluginSettingValue>;
  /** Secret keys that have a value; secret values themselves are never sent. */
  secrets_set: string[];
}

/** Props every plugin page component receives. */
export interface PluginPageProps {
  plugin: PluginInfo;
  page: PluginPageInfo;
}
