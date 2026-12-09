// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useQuery } from "@tanstack/react-query";
import { HOST_API_VERSION } from "./hostModules";
import type {
  PluginCatalogEntry,
  PluginCatalogResponse,
  PluginContributions,
  PluginInfo,
  PluginManifestResponse,
  PluginPageInfo,
  PluginSettingsResponse,
  PluginSettingValue,
} from "./types";

export const PLUGINS_API = "/plugins-api";

/**
 * Installed plugins (enabled or not), from the backend's runtime manifest. Any failure (an older
 * backend without the endpoint, a network error) means "no plugins": plugins
 * must never be able to keep the app from loading.
 */
export async function fetchPlugins(): Promise<PluginInfo[]> {
  try {
    const res = await fetch(`${PLUGINS_API}/`, { cache: "no-store" });
    if (!res.ok) return [];
    if (!(res.headers.get("content-type") ?? "").includes("json")) return [];
    const data = (await res.json()) as PluginManifestResponse;
    return Array.isArray(data?.plugins) ? data.plugins : [];
  } catch {
    return [];
  }
}

/**
 * The plugin list for the management page. Unlike usePlugins(), errors are reported (not hidden), and it
 * refreshes while the page is open so service and model status stay current.
 */
export function usePluginsAdmin() {
  return useQuery({
    queryKey: ["plugins", "admin"],
    queryFn: async (): Promise<PluginInfo[]> => {
      const res = await fetch(`${PLUGINS_API}/`, { cache: "no-store" });
      if (!res.ok) throw new Error(`The plugin API answered ${res.status}`);
      const data = (await res.json()) as PluginManifestResponse;
      return Array.isArray(data?.plugins) ? data.plugins : [];
    },
    refetchInterval: 10_000,
  });
}

/** The marketplace catalog. An older backend without it reads as an empty catalog. */
export function usePluginCatalog() {
  return useQuery({
    queryKey: ["plugins", "catalog"],
    queryFn: async (): Promise<PluginCatalogEntry[]> => {
      const res = await fetch(`${PLUGINS_API}/catalog/`, { cache: "no-store" });
      if (res.status === 404) return [];
      if (!res.ok) throw new Error(`The plugin catalog answered ${res.status}`);
      const data = (await res.json()) as PluginCatalogResponse;
      return Array.isArray(data?.items) ? data.items : [];
    },
    staleTime: 30_000,
  });
}

/** What a plugin adds, from the backend's summary or (older backends) its own lists. */
export function contributionsOf(plugin: PluginInfo): PluginContributions {
  return (
    plugin.contributes ?? {
      pages: plugin.pages.length,
      services: plugin.services.length,
      backend: plugin.has_backend,
      settings: plugin.settings.length,
      models: plugin.models?.length ?? 0,
    }
  );
}

/** Whether the admin has enabled the plugin (older backends only list enabled ones). */
export function isEnabled(plugin: PluginInfo): boolean {
  return plugin.enabled ?? plugin.status !== "disabled";
}

export function usePlugins() {
  const query = useQuery({
    queryKey: ["plugins"],
    queryFn: fetchPlugins,
    staleTime: 60_000,
    retry: 0,
  });
  return { plugins: query.data ?? [], isLoading: query.isPending };
}

/**
 * Whether `version` satisfies `range`. Supports what plugin manifests use:
 * "^X[.Y[.Z]]", "X[.Y[.Z]]" (exact), and "*".
 */
export function satisfies(version: string, range: string): boolean {
  const parse = (v: string) =>
    v
      .trim()
      .split(".")
      .map((part) => Number.parseInt(part, 10));
  const r = range.trim();
  if (r === "*" || r === "") return true;
  const [vMaj, vMin = 0, vPat = 0] = parse(version);
  if (r.startsWith("^")) {
    const [maj, min = 0, pat = 0] = parse(r.slice(1));
    if ([maj, min, pat].some(Number.isNaN)) return false;
    if (vMaj !== maj) return false;
    if (vMin !== min) return vMin > min;
    return vPat >= pat;
  }
  const exact = parse(r);
  if (exact.some(Number.isNaN)) return false;
  return [vMaj, vMin, vPat].every((n, i) => n === (exact[i] ?? 0));
}

/** Plugins this host can run: loaded by the backend, and API-compatible. */
export function runnablePlugins(plugins: PluginInfo[]): PluginInfo[] {
  return plugins.filter((p) => {
    if (p.status !== "loaded") return false;
    if (!satisfies(HOST_API_VERSION, p.host_api ?? "^1")) {
      console.warn(
        `Plugin ${p.id} needs host API ${p.host_api}; this TT-Studio provides ${HOST_API_VERSION}. Not loading its pages.`
      );
      return false;
    }
    return true;
  });
}

export interface ResolvedPluginPage {
  plugin: PluginInfo;
  page: PluginPageInfo;
}

/** Every page of every runnable plugin. */
export function pluginPages(plugins: PluginInfo[]): ResolvedPluginPage[] {
  return runnablePlugins(plugins).flatMap((plugin) =>
    plugin.pages.map((page) => ({ plugin, page }))
  );
}

/** Plugin pages that work with deployments of `modelType`. */
export function pluginPagesForModelType(
  plugins: PluginInfo[],
  modelType: string | null | undefined
): ResolvedPluginPage[] {
  const wanted = (modelType ?? "").toLowerCase();
  if (!wanted) return [];
  return pluginPages(plugins).filter(({ page }) =>
    page.model_types.some((t) => t.toLowerCase() === wanted)
  );
}

export async function getPluginSettings(
  pluginId: string
): Promise<PluginSettingsResponse> {
  const res = await fetch(
    `${PLUGINS_API}/${encodeURIComponent(pluginId)}/settings/`
  );
  if (!res.ok) throw new Error(`Could not load settings (${res.status})`);
  return res.json();
}

export async function savePluginSettings(
  pluginId: string,
  values: Record<string, PluginSettingValue>
): Promise<PluginSettingsResponse> {
  const res = await fetch(
    `${PLUGINS_API}/${encodeURIComponent(pluginId)}/settings/`,
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ values }),
    }
  );
  if (!res.ok) {
    let detail = `${res.status}`;
    try {
      const body = await res.json();
      detail = body?.error ?? body?.detail ?? JSON.stringify(body);
    } catch {
      // keep the status code
    }
    throw new Error(`Could not save settings: ${detail}`);
  }
  return res.json();
}
