// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

/**
 * Runtime implementation of `@tt-studio/plugin-sdk`.
 *
 * Plugin pages import "@tt-studio/plugin-sdk"; the import map resolves that to
 * /host/plugin-sdk.js, which re-exports this module's exports from the host.
 * The public types live in packages/plugin-sdk/index.d.ts and must match.
 * Every name exported here must also be listed in SDK_EXPORTS (hostModules.ts).
 *
 * Plugin-scoped helpers (the plugin's own backend and services) come from
 * usePlugin(), bound to the page's plugin. pluginFetch/serviceFetch are also
 * exported standalone, taking the plugin id explicitly, for code that runs
 * outside a component.
 */

import { useCallback, useContext, useEffect, useMemo, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { addToast } from "@tenstorrent/vesper/toast";
import { useTheme as useVesperTheme } from "@tenstorrent/vesper/theme-switcher";
import { useHealthyModels } from "@/src/vesper/hooks/use-healthy-models";
import { ModelToolbar } from "@/src/vesper/components/model-toolbar";
import { HOST_API_VERSION } from "./hostModules";
import { PluginContext } from "./context";
import { PLUGINS_API, getPluginSettings, savePluginSettings } from "./api";
import type { PluginSettingValue } from "./types";

/** fetch()'s options argument. */
type FetchInit = Parameters<typeof fetch>[1];

export { HOST_API_VERSION, ModelToolbar };

/** Vesper toasts: toast({ variant: "success" | "danger" | ..., content }). */
export const toast = addToast;

const joinPath = (base: string, path: string) =>
  `${base}/${path.replace(/^\/+/, "")}`;

/** URL of a path on a deployed model, through the backend's generic deployment proxy. */
export function proxyUrl(deployId: string, path: string): string {
  return joinPath(`/models-api/proxy/${encodeURIComponent(deployId)}`, path);
}

/** URL of a plugin's own backend route (/plugins-api/<id>/api/<path>). */
export function pluginUrl(pluginId: string, path: string): string {
  return joinPath(`${PLUGINS_API}/${encodeURIComponent(pluginId)}/api`, path);
}

/** URL of a path on one of a plugin's services (/plugins-api/<id>/svc/<service>/<path>). */
export function serviceUrl(
  pluginId: string,
  serviceId: string,
  path: string
): string {
  return joinPath(
    `${PLUGINS_API}/${encodeURIComponent(pluginId)}/svc/${encodeURIComponent(serviceId)}`,
    path
  );
}

/** URL of a static file shipped in the plugin's directory (/plugins-api/<id>/assets/<path>). */
export function assetUrl(pluginId: string, path: string): string {
  return joinPath(
    `${PLUGINS_API}/${encodeURIComponent(pluginId)}/assets`,
    path
  );
}

/** fetch() a deployed model through the backend's generic deployment proxy. */
export function proxyFetch(
  deployId: string,
  path: string,
  init?: FetchInit
): Promise<Response> {
  return fetch(proxyUrl(deployId, path), init);
}

/** fetch() a plugin's own backend routes (/plugins-api/<id>/api/<path>). */
export function pluginFetch(
  pluginId: string,
  path: string,
  init?: FetchInit
): Promise<Response> {
  return fetch(pluginUrl(pluginId, path), init);
}

/** fetch() one of a plugin's services (/plugins-api/<id>/svc/<service>/<path>). */
export function serviceFetch(
  pluginId: string,
  serviceId: string,
  path: string,
  init?: FetchInit
): Promise<Response> {
  return fetch(serviceUrl(pluginId, serviceId, path), init);
}

// One <style> element per distinct stylesheet, shared by every mounted user and removed with the last one.
const styleUsers = new Map<string, { el: HTMLStyleElement; users: number }>();

/**
 * Inject a stylesheet while the calling component is mounted. Plugin code can't rely on the host's Tailwind
 * classes (only those used by core are compiled), so a plugin ships its own CSS, e.g.
 * `import css from "./styles.css?inline"; useStyles(css);`. Use the --vesper-* CSS variables to follow the theme.
 */
export function useStyles(css: string): void {
  useEffect(() => {
    let entry = styleUsers.get(css);
    if (!entry) {
      const el = document.createElement("style");
      el.setAttribute("data-tt-plugin-style", "");
      el.textContent = css;
      document.head.appendChild(el);
      entry = { el, users: 0 };
      styleUsers.set(css, entry);
    }
    entry.users += 1;
    return () => {
      const current = styleUsers.get(css);
      if (!current) return;
      current.users -= 1;
      if (current.users <= 0) {
        current.el.remove();
        styleUsers.delete(css);
      }
    };
  }, [css]);
}

function usePluginContext() {
  const ctx = useContext(PluginContext);
  if (!ctx) {
    throw new Error("Plugin SDK hooks must be used inside a plugin page");
  }
  return ctx;
}

/**
 * The plugin and page being rendered, with helpers bound to it: pluginFetch(path, init),
 * serviceFetch(serviceId, path, init), and the matching URL builders pluginUrl, serviceUrl, assetUrl
 * (for <img src>, downloads and anything else that needs a URL rather than a fetch).
 */
export function usePlugin() {
  const { plugin, page } = usePluginContext();
  return useMemo(
    () => ({
      plugin,
      page,
      pluginFetch: (path: string, init?: FetchInit) =>
        pluginFetch(plugin.id, path, init),
      serviceFetch: (serviceId: string, path: string, init?: FetchInit) =>
        serviceFetch(plugin.id, serviceId, path, init),
      pluginUrl: (path: string) => pluginUrl(plugin.id, path),
      serviceUrl: (serviceId: string, path: string) =>
        serviceUrl(plugin.id, serviceId, path),
      assetUrl: (path: string) => assetUrl(plugin.id, path),
    }),
    [plugin, page]
  );
}

/**
 * Healthy deployments whose model type is `modelType` (or any of several),
 * matched on the backend's raw type string, so types this frontend has never
 * heard of work too. The deployment a page was opened for is picked first.
 */
export function useDeployedModels(modelType: string | string[]) {
  return useHealthyModels(modelType);
}

/** The plugin's settings, and a save() that PATCHes changed values. */
export function usePluginSettings() {
  const { plugin } = usePluginContext();
  const queryClient = useQueryClient();
  const queryKey = useMemo(() => ["plugin-settings", plugin.id], [plugin.id]);
  const query = useQuery({
    queryKey,
    queryFn: () => getPluginSettings(plugin.id),
  });
  const save = useCallback(
    async (values: Record<string, PluginSettingValue>) => {
      const next = await savePluginSettings(plugin.id, values);
      queryClient.setQueryData(queryKey, next);
      return next;
    },
    [plugin.id, queryClient, queryKey]
  );
  return {
    values: query.data?.values ?? {},
    secretsSet: query.data?.secrets_set ?? [],
    isLoading: query.isPending,
    error: query.error,
    save,
  };
}

const darkQuery = () =>
  typeof window !== "undefined" && window.matchMedia
    ? window.matchMedia("(prefers-color-scheme: dark)")
    : null;

/**
 * The active theme. `theme` is the user's choice ("system" | "light" | "dark");
 * `resolved` is what's on screen ("light" | "dark").
 */
export function useTheme() {
  const [theme] = useVesperTheme();
  const [systemDark, setSystemDark] = useState(
    () => darkQuery()?.matches ?? false
  );
  useEffect(() => {
    const mq = darkQuery();
    if (!mq) return;
    const onChange = (e: MediaQueryListEvent) => setSystemDark(e.matches);
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, []);
  const resolved: "light" | "dark" =
    theme === "system" ? (systemDark ? "dark" : "light") : theme;
  return { theme, resolved };
}
