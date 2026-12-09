# @tt-studio/plugin-sdk

The API TT-Studio gives plugin pages, and a Vite preset for building them. See
[dev-docs/plugin-system-design.md](../../../../dev-docs/plugin-system-design.md)
for the plugin system as a whole, and
[examples/plugins/hello-world](../../../../examples/plugins/hello-world) for a
working plugin.

## How a plugin page runs

A `kind = "module"` page is an ES module whose **default export is a React
component**. TT-Studio imports it at runtime and renders it inside its own
layout, so the page shares the host's React, router, react-query and theme.

That works because a plugin never bundles those modules. It imports them by
their bare names, and TT-Studio's import map resolves each one to a small shim
that re-exports the host's instance:

| Import | Resolves to |
|---|---|
| `react`, `react/jsx-runtime` | the host's React 19 |
| `react-dom`, `react-dom/client` | the host's ReactDOM |
| `react-router-dom` | the host's router (v6) |
| `@tt-studio/plugin-sdk` | the API below |

Everything else (three.js, chart libraries, …) is bundled into the plugin.

## Building

```js
// vite.config.js
import { defineConfig } from "vite";
import { ttStudioPluginPreset } from "@tt-studio/plugin-sdk/vite";

export default defineConfig(ttStudioPluginPreset({ entry: "src/index.tsx" }));
```

The output is `dist/index.js`. Point the manifest's `[[page]] entry` at it.

**CSS.** TT-Studio's Tailwind build only contains the classes core uses, so a
plugin can't rely on arbitrary Tailwind classes. Ship your own CSS and inject it
with `useStyles` (library mode doesn't inject CSS files on its own):

```tsx
import css from "./styles.css?inline";
import { useStyles } from "@tt-studio/plugin-sdk";
export default function Page() { useStyles(css); /* … */ }
```

Prefix your class names (e.g. `.my-plugin-…`) so they can't collide with core's.
For colours, use the vesper CSS variables: they're global and switch with the
light/dark theme. The semantic ones to use:

| Use | Variables (`--vesper-color-…`) |
|---|---|
| Surfaces | `background-primary`, `background-secondary`, `background-tertiary`, `background-disabled` |
| Text | `text-primary`, `text-secondary`, `text-tertiary`, `text-disabled`, `text-on-color`, `text-link-default`, `text-link-hover` |
| Borders | `border-primary`, `border-secondary`, `border-tertiary`, `border-strong`, `border-focus` |
| Accent (buttons, selection) | `background-accent-base`, `background-accent-subtle`, `border-accent-base`, `text-accent`, `icon-accent` |
| Status | `background-{success,warning,error,info}-{base,subtle}`, `border-{success,warning,error,info}-{base,subtle}`, `text-{success,warning,error,info}` |

`ttStudioPluginPreset()` minifies the bundle (Vite doesn't for ES library builds).

## API (`host_api` 1.x)

```ts
import {
  usePlugin, useDeployedModels, usePluginSettings, useTheme, useStyles,
  ModelToolbar, toast, proxyFetch, proxyUrl,
  type PluginPageProps,
} from "@tt-studio/plugin-sdk";
```

| Export | What it does |
|---|---|
| `usePlugin()` | `{ plugin, page, pluginFetch(path, init?), serviceFetch(serviceId, path, init?), pluginUrl(path), serviceUrl(serviceId, path), assetUrl(path) }`, bound to this plugin: `pluginFetch`/`pluginUrl` → `/plugins-api/<id>/api/<path>`, `serviceFetch`/`serviceUrl` → `/plugins-api/<id>/svc/<service>/<path>`, `assetUrl` → a file in the plugin's directory. Use the URL builders where you need a URL rather than a fetch (`<img src>`, downloads). |
| `useDeployedModels(type)` | `{ models, selected, setSelectedId, isLoading }`: healthy deployments of a model type (string or list), matched on the backend's type string. Plugins use models; they never deploy them. |
| `usePluginSettings()` | `{ values, secretsSet, isLoading, error, save(values) }`. Secret values are never sent to the page. |
| `useTheme()` | `{ theme, resolved }`, where `resolved` is `"light"` or `"dark"`. |
| `ModelToolbar` | The model picker bar used by the built-in demo pages. |
| `toast(options)` | Vesper toasts: `{ content, variant?, timeout? }`. |
| `proxyFetch(deployId, path, init?)`, `proxyUrl(deployId, path)` | Call a deployed model through `/models-api/proxy/<deployId>/<path>` (any method, streamed). |
| `useStyles(css)` | Inject a stylesheet while the component is mounted. |
| `pluginFetch(pluginId, …)`, `serviceFetch(pluginId, …)`, `pluginUrl(pluginId, …)`, `serviceUrl(pluginId, …)`, `assetUrl(pluginId, …)` | Unbound versions of the helpers on `usePlugin()`, for code outside components. |
| `HOST_API_VERSION` | The host's plugin API version. |

The SDK hooks only work inside a plugin page (TT-Studio provides the plugin
context there).

## Iframe pages

A `kind = "iframe"` page embeds a URL served by one of the plugin's services,
same-origin through `/plugins-api/<id>/svc/…`. TT-Studio posts the theme to the
frame on load and on change:

```js
window.addEventListener("message", (e) => {
  if (e.origin === location.origin && e.data?.type === "tt-studio:theme") {
    document.documentElement.dataset.theme = e.data.theme; // "light" | "dark"
  }
});
```
