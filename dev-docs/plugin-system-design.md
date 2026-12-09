# TT-Studio plugin system: design

Status: **draft for review, prototype on this branch** · Target branch: `dev` · Tracking: stage 1 of the plugin work (the plugin system itself). Stage 2 designs individual plugins, starting with a 3D generation studio.

## Summary

TT-Studio can only gain a new feature by editing core code and shipping new images. Pages are compiled into the prebuilt frontend image, backend routes are a static list, settings are a closed whitelist, and docker-control only allows a hard-coded set of images.

This design adds a **plugin system**. A plugin is a directory with a `plugin.toml` manifest. It can contribute any of:

- **pages** in the TT-Studio shell
- **services** (helper containers, without Tenstorrent hardware)
- **backend API routes**
- **settings**

Users install and enable plugins with `run.py`. The prebuilt GHCR images load enabled plugins at runtime, so a plugin never needs a rebuild of core.

**Models are out of scope.** Plugins do not define model types, deploy models, or hold Tenstorrent chips. New models and model types (for example a 3D generation model) come in through the model path: the tt-inference-server catalog or tt-model-manager community bundles. That path is designed separately. Plugins **use** models that were deployed that way, through a read-only view of deployments and a generic proxy.

The work lands as four PRs (see [Rollout](#rollout)).

## Goals

- Add an optional feature (page, service, API, settings) **without editing core** and **without rebuilding the core images**.
- Plugins look and behave like built-in features: same layout, nav, theme and toasts.
- Plugin pages can work with deployed models of a given type, without new backend code per modality.
- Built-in features keep working unchanged.
- Small, reviewable PRs, each useful on its own.

## Non-goals (v1)

- **Models.** Adding model types, deploying or serving models, chip allocation, and launchers all belong to the model path. A plugin that needs a new kind of model depends on that model being supported there first.
- **Tenstorrent hardware access from plugins.** Plugin containers get no `/dev/tenstorrent` devices and no chip slots. Anything that runs on the cards is a model.
- **Sandboxing untrusted plugins.** v1 plugins are trusted code, installed by the machine's admin (see [Security](#security-and-trust)).
- A hosted plugin registry or store. v1 installs from a local path or a git URL.
- Hot reload of plugin backend code. Enabling or disabling a plugin restarts the backend.
- Migrating the existing marketplace apps to plugins (see [Open questions](#open-questions)).

## Where core is closed today

Findings from `dev` @ `8a95b01`. Paths are relative to the repo root.

| Area | Today | Why it blocks a plugin |
|---|---|---|
| Routes and pages | Static `getRoutes()` array (`app/frontend/src/routes/route-config.tsx`), every page imported eagerly, no `import()` anywhere. The frontend ships as a prebuilt nginx image. | No way to add a page without rebuilding the frontend. |
| Navigation | Static `SIDEBAR_ITEMS` and demo-link logic in `app/frontend/src/vesper/layout/components/sidebar.tsx`. | No way to add a nav entry. |
| Backend routes | Static `urlpatterns` (`app/backend/api/urls.py`) and `INSTALLED_APPS`. No `entry_points` or plugin discovery. | No way to add an API. |
| Calling a deployed model | One hand-written view per modality in `app/backend/model_control/urls.py`. The OpenAI passthrough is chat-only. | A page that talks to a deployed model in a new way needs new core views. |
| Containers | Marketplace apps (`shared_config/marketplace_config.py`) are a static list, and open in a new tab on their own host port. | Not extensible, and doesn't live inside the shell. |
| Image policy | docker-control's `ALLOWED_IMAGES` is a hard-coded prefix list (`docker-control-service/config.py:27-38`). | Rejects any image not on the list. |
| Settings | `user_config._ENV_KEYS` is a closed whitelist, and `save_user_config` rejects unknown keys. | Plugins can't store settings. |
| Edge proxy | nginx `location` blocks are baked into the frontend image (`app/frontend/nginx.conf`). | Plugins can't add URL prefixes. |

## Design overview

```
                      plugins dir (host)            ~/.tt-studio/plugins  or  <repo>/plugins
                      ├── tt-3d-studio/
                      │   ├── plugin.toml           manifest
                      │   ├── web/dist/index.js     page module (optional)
                      │   └── backend/…             Django app (optional)
                      └── plugins.lock.json         enabled set + consent record (written by run.py)
                                 │  read-only bind mount → /plugins
      ┌──────────────────────────┼───────────────────────────────────────────┐
      │ backend (Django)         ▼                                           │
      │  PluginRegistry ── loads manifests at startup                        │
      │   ├─ plugin Django apps  mounted at /plugins/<id>/api/               │
      │   ├─ plugin services     started/stopped via docker-control          │
      │   ├─ GET /plugins/       runtime manifest for the frontend           │
      │   ├─ GET /plugins/<id>/assets/*   static page assets                 │
      │   └─ /models/proxy/<deploy_id>/<path>   generic deployment proxy     │
      └──────────────────────────────────────────────────────────────────────┘
      ┌──────────────────────────────────────────────────────────────────────┐
      │ frontend (prebuilt)                                                  │
      │  boot: fetch /plugins-api/ → merge routes and nav                    │
      │  import map: react, react-dom, react-router-dom, @tt-studio/plugin-sdk│
      │              → host-provided shims (one shared instance)             │
      │  <PluginPage> → import(entry) → render inside vesper Layout          │
      └──────────────────────────────────────────────────────────────────────┘
```

Core ships two new generic pieces once: an nginx `location /plugins-api/` → backend `/plugins/`, and the host SDK. After that, no plugin needs a core image change.

## The plugin package

A plugin is a directory named after its id (`^[a-z][a-z0-9-]{1,40}$`). Only `plugin.toml` is required.

```
tt-3d-studio/
├── plugin.toml
├── README.md
├── web/                # optional: page module(s), built with the plugin SDK
│   └── dist/index.js
├── backend/            # optional: a Django app package
│   └── tt_3d_studio/{__init__.py, apps.py, urls.py, views.py}
└── assets/icon.svg     # optional
```

### Manifest (`plugin.toml`)

Every section is optional except `[plugin]`. This follows the existing data-not-code style of `community_overrides.toml` and `marketplace_config.py`.

```toml
schema_version = 1

[plugin]
id          = "tt-3d-studio"
name        = "3D Studio"
version     = "0.1.0"
description = "Generate and view 3D meshes with deployed 3D models."
tt_studio   = ">=2.14"          # core versions this plugin supports
host_api    = "^1"              # frontend plugin SDK major version
homepage    = "https://github.com/…"

# ---- Pages in the TT-Studio shell ---------------------------------------------
[[page]]
id          = "studio"
route       = "/3d-studio"              # must start with /, must not collide with core
title       = "3D Studio"
icon        = "assets/icon.svg"
kind        = "module"                  # module | iframe
entry       = "web/dist/index.js"       # module: ES module, default export = React component
nav         = "sidebar"                 # sidebar | demo | none
model_types = ["mesh_generation"]       # optional: deployed model types this page works with.
                                        # Types are defined by the model path, never by the plugin.

# ---- Helper containers (no Tenstorrent hardware) -------------------------------
[[service]]
id             = "mesh-tools"
image          = "ghcr.io/example/mesh-tools:0.1.0"
container_port = 8000                    # reachable only through the backend; no host port
health_path    = "/health"
volumes        = { "tt_plugin_tt-3d-studio_gallery" = "/data" }   # named volumes only
env            = { "GALLERY_DIR" = "/data" }

# ---- Backend routes ------------------------------------------------------------
[backend]
django_app = "tt_3d_studio"             # importable from backend/; mounted at /plugins/tt-3d-studio/api/

# ---- Settings ------------------------------------------------------------------
[[setting]]
key     = "default_steps"
type    = "int"                         # string | int | float | bool | secret
default = 30
label   = "Default generation steps"
```

The backend validates the manifest at load time (a pydantic model, `schema_version` gated). It rejects a plugin with a clear error in the log and the UI, and never takes the stack down.

There is no way to declare a model type, a model, a launcher or a chip requirement in a manifest. A `model_types` entry on a page only *references* a type. If that type isn't known to core (no deployment of it can exist), the page still loads; it simply shows no models to pick from. The [3D example](#worked-example-the-3d-studio-stage-2-preview) shows what that means in practice.

## Backend

### Plugin registry and loading

`app/backend/plugins/` is a new Django app:

- `manifest.py` holds the pydantic schema and validation.
- `registry.py` holds `PluginRegistry`. It reads `/plugins/plugins.lock.json` (the enabled set) and loads each enabled plugin's manifest. It does this in `AppConfig.ready()`, the same startup-hook pattern `docker_control/apps.py` uses.
- `views.py` serves:
  - `GET /plugins/`: enabled plugins with their pages, nav entries and settings schema (no secrets). The frontend fetches this at boot.
  - `GET /plugins/<id>/assets/<path>`: the plugin's static files from the read-only mount, with correct MIME types and `Cache-Control` keyed on plugin version. Paths are confined to the plugin dir.

**Django apps.** In `api/settings.py`, `INSTALLED_APPS` is extended with each enabled plugin's `[backend].django_app`. `/plugins/<id>/backend` goes on `sys.path` for this. In `api/urls.py`, `path("plugins/<id>/api/", include(f"{app}.urls"))` is appended per plugin. Both run at import time, which is why enable and disable restart the backend. A plugin app that fails to import is skipped and reported; core still starts.

### Using deployed models

Plugins never deploy models, but their pages and backends need to find and call them. Two read-only pieces cover that:

- **Discovery.** The existing deployed-models API (`/docker/…` deployments, surfaced in the frontend through `useHealthyModels`) is exposed to plugins as-is through the SDK, filtered by model type string. No new backend endpoint is needed.
- **Calls: generic deployment proxy (PR 1).** `/models/proxy/<deploy_id>/<path:rest>` forwards any method to `http://<internal_url>/<rest>`:
  - request and response are streamed (SSE, chunked and binary bodies such as GLB files)
  - `auth_headers(deploy)` is added the way existing views do it
  - hop-by-hop headers are dropped
  - the deploy id is resolved through `get_deploy_cache()`

  A page that calls a deployed model in a new way needs no new core view. Built-in modalities keep their dedicated views and can migrate later where the view adds nothing. The proxy is also useful without plugins (scripts, API page examples).

Plugin backend apps call deployed models through the same proxy logic (an importable helper), not by reading deployment internals.

### Plugin services (PR 4)

A `[[service]]` is a helper container: a mesh converter, a gallery store, a third-party web UI. It is **not** a model, and the backend enforces that:

- no `devices`, no chip slot, no `/dev/tenstorrent`;
- no `ModelDeployment` record; services are tracked in their own small store in the backend volume (`plugin_services.json`), so the chip allocator and deployments page are untouched;
- it joins `tt_studio_network` with **no host port**. Pages and plugin backends reach it through `/plugins/<id>/svc/<service>/<path>`, a proxy route scoped to that plugin's own services;
- it starts when the plugin is enabled (and on stack start), stops when the plugin is disabled, and is health-checked on `health_path`.

The launch code reuses the marketplace launcher (`marketplace_utils._launch`: image pull, `run_container`, readiness polling) rather than duplicating it.

### docker-control image policy (PR 4)

The service keeps enforcing the policy itself; trusting the backend's word would weaken it. It mounts the plugins dir read-only and, on every run request for a `tt_plugin_*` container, reads `plugins.lock.json`. Only the exact `image` references recorded there for an **enabled** plugin are allowed, and only for that plugin's own containers. The backend has the same read-only mount, so it can't widen the list. Plugin images never widen what the rest of TT-Studio may run (`docker-control-service/plugin_policy.py`).

For containers labelled as plugin services, docker-control also refuses `devices` and `privileged`, and only accepts named volumes prefixed `tt_plugin_<id>_`. No host bind mounts.

### Settings (PR 2)

Plugin settings live in their own file, `backend_volume/plugin_settings.json` (mode 0600, atomic writes), shaped `{plugin_id: {key: value}}`, so core secrets in `user_config.env` stay untouched. Values are validated against the manifest's `[[setting]]` schema. `secret` values are never returned by the API; it reports only which secrets are set. The API is `GET/PATCH /plugins/<id>/settings/`. Service env values can reference `{settings.<key>}`, and changing a setting recreates the plugin's services so they pick it up.

Plugin backends read settings (secrets included) through `plugins.sdk.get_settings(plugin_id)`. `plugins.sdk` is the only supported Python API for plugin backends; it also offers `service_url()` and a read-only `deployed_models()`.

## Frontend

### Runtime manifest

At boot, after `FirstRunGuard` has its settings, the app fetches `/plugins-api/` (react-query, cached). Then:

- `getRoutes()` merges plugin `[[page]]` routes before the `*` catch-all, each as `<PluginPage plugin=… page=…/>`. Routes that collide with core are rejected.
- Sidebar: `nav = "sidebar"` pages get a sidebar item. `nav = "demo"` pages appear in the demo list when a healthy deployment of one of their `model_types` exists, like built-in demos do today.
- The deployments page's "Open …" menu offers plugin pages whose `model_types` match the deployment, alongside the built-in page.

This change only *adds* plugin entries to the routes and nav. It doesn't change how built-in model types map to built-in pages; that mapping belongs to the model path.

### Loading page modules: import map + host SDK

A `kind = "module"` page is an ES module whose default export is a React component. To render inside the host tree it must use **the host's** React, ReactDOM, router and react-query instances (otherwise hooks and context break). The approach, with no module-federation tooling:

1. `main.tsx` publishes the shared instances on `window.__TT_STUDIO_HOST__` before mounting.
2. The frontend build emits small shim modules (`/host/react.js`, `/host/react-dom.js`, `/host/jsx-runtime.js`, `/host/react-router-dom.js`, `/host/plugin-sdk.js`). Each re-exports named bindings from that global; they're generated from the real export lists at build time.
3. `index.html` gets an import map (via the existing `transformIndexHtml` plugin in `vite.config.ts`):
   ```html
   <script type="importmap">{"imports":{
     "react":"/host/react.js","react/jsx-runtime":"/host/jsx-runtime.js",
     "react-dom":"/host/react-dom.js","react-router-dom":"/host/react-router-dom.js",
     "@tt-studio/plugin-sdk":"/host/plugin-sdk.js"}}</script>
   ```
4. `<PluginPage>` does `await import(/* @vite-ignore */ "/plugins-api/<id>/assets/<entry>")`. It renders the default export inside the vesper `Layout` and the existing per-page `PageErrorBoundary`, so a crashing plugin shows an error card, not a blank app.

Plugins build with Vite library mode, with the shared packages marked external. The SDK ships a Vite preset that does this.

### The plugin SDK (`@tt-studio/plugin-sdk`)

A new package in the repo (`app/frontend/packages/plugin-sdk`), published to npm for out-of-tree plugins. It is the plugin's only supported API. Its major version is `host_api`, and the host refuses a plugin whose `host_api` it doesn't satisfy.

v1 surface, taken from what the image-generation page actually uses:

| Export | Purpose |
|---|---|
| `useDeployedModels(typeId)` | wraps `useHealthyModels`: `{models, selected, setSelectedId}` for already-deployed models of that type, honouring `location.state.containerID` |
| `ModelToolbar` | the standard model picker bar |
| `PromptComposer` | shared prompt input (after vesper-parity lands) |
| `toast` | vesper toasts |
| `proxyFetch(deployId, path, init)` | fetch a deployed model through `/models-api/proxy/<deployId>/…` |
| `usePlugin()` | `{plugin, page, pluginFetch(path, init), serviceFetch(serviceId, path, init), pluginUrl(path), serviceUrl(serviceId, path), assetUrl(path)}`, bound to the current plugin. The URL builders are for `<img src>` and downloads |
| `pluginFetch(pluginId, path, init)` / `serviceFetch(pluginId, serviceId, path, init)` | the same, outside a component |
| `usePluginSettings()` | `{values, secretsSet, isLoading, error, save(values)}` |
| `useTheme()` | light/dark |
| `useStyles(css)` | inject the plugin's stylesheet while mounted. Plugins can't use core's Tailwind classes; the SDK README lists the `--vesper-color-*` theme variables to use |
| `proxyUrl(deployId, path)` | URL form of `proxyFetch` |
| `ttStudioPluginPreset()` | Vite preset: library-mode ES build, shared modules external, minified (Vite doesn't minify ES library builds) |

Page components receive `{plugin, page}` as props.

The SDK has no deploy, stop or chip APIs. A page that needs a model that isn't deployed links to the core deploy flow.

**CSS.** Tailwind v4 emits only the classes it finds in core sources, so plugins ship their own CSS (the preset keeps it on-theme). The vesper CSS variables are global and work as-is.

### Iframe pages

A `kind = "iframe"` page embeds a URL served by one of the plugin's services, through the service proxy, so it is same-origin and passes `X-Frame-Options: SAMEORIGIN`. Inside the shell, a `postMessage` bridge passes the theme (the prototype sends only the theme; selected deployment and navigation are to do). This suits plugins built around an existing web UI, or written in another framework. It gets crash isolation, at the cost of a less native feel.

### nginx (one-time core change)

```nginx
location /plugins-api/ {
    proxy_pass http://tt-studio-backend-api:8000/plugins/;
    proxy_set_header Host $host;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_buffering off;
}
```

`/models-api/proxy/` is already covered by the existing `/models-api/` block. That block needs `proxy_buffering off` (or the proxy view sets `X-Accel-Buffering: no`) so streamed responses aren't held back.

## Model requirements

Plugins still don't define, deploy or serve models. But a plugin built around a model (the 3D studio around
Hunyuan3D) needs a way to say which model it works with, so installing the plugin can fetch it. A manifest declares
these as `[[model]]` entries: **tt-model-manager bundles on the Hugging Face Hub**.

```toml
[[model]]
id          = "hunyuan3d"                          # local id
repo        = "tenstorrent/hunyuan3d-2.1-blackhole" # HF repo of a tt-model-manager bundle
model_type  = "mesh_generation"                    # what TT-Studio serves it as (a reference, defined by the model path)
required    = true                                 # false: the plugin works without it
pull        = "on_enable"                          # on_enable (default) | manual
with_weights = false                               # also download HF weights at pull time (tt-model pull --with-weights)
size_hint   = "about 28 GB"
description = "Why the plugin needs it"
```

- **Install step.** `run.py plugin enable` lists the models in the consent prompt. After enabling, it pulls every
  `on_enable` model with TT-Studio's pinned tt-model-manager (`.artifacts/tt-model-manager/.venv/bin/tt-model pull`,
  with `HF_TOKEN` for gated or private repos). A bundle already in tt-model-manager's local index is not pulled
  again. `--skip-models` defers the pulls.
- **Failure doesn't undo the enable.** The plugin never runs the model itself. A failed pull is recorded and shown,
  with a retry command (`run.py plugin models <id> --pull`, which also pulls `manual` ones).
- **Status.** Pull results go into `plugins.lock.json` (`plugins.<id>.models.<repo>: {status, detail, at}`), which
  the backend reads (it can't run tt-model itself). The Plugins page shows each model's install state and its running
  deployments (matched on the deployment's `repo_id`), with a link to deploy it the normal way.
- **Removal leaves models in place.** They're large and may be shared with other plugins or used directly;
  `tt-model rm` removes one.
- **No revision pinning yet:** `tt-model pull` takes a repo, not a revision.

## Plugin management UI and marketplace

A core **Plugins** page (`/plugins`, in the sidebar) replaces the Settings tab; Settings no longer has a Plugins tab.

- **Installed:** every installed plugin, enabled or not, with its status: Enabled, Disabled, Error, or "Changed since
  enabled" when `plugin.toml` changed after consent. Each opens a detail view with pages, services, model
  requirements and their install state, the permissions granted at enable, settings, and the manage commands.
- **Marketplace:** v1 has no hosted index. The listing merges a bundled `plugins/catalog.json` (the examples plus
  "coming soon" placeholders), a host-written `<plugins dir>/catalog.local.json` (`run.py plugin add` records every
  local or git plugin there, so it stays reinstallable), and every installed plugin described from its manifest.
- **Installing stays on the host.** The backend has a read-only view of plugins, and consent is given on the host, by
  design. "Install" opens a dialog previewing what the plugin contributes, the permissions it gets and the models it
  will pull, with the exact `run.py` commands to copy. A one-click install would need a host-side installer with its
  own authentication; that's an open question below.
- **Plugin metadata for listings:** `[plugin]` takes `publisher`, `icon` (a file in the plugin), `tags` (up to 8)
  and `license`.

API: `GET /plugins/` lists installed plugins (`status`, `enabled_at`, `contributes`, `permissions`, `models` with
`install` and `deployments`, `commands`); `GET /plugins/catalog/` lists the marketplace; `GET /plugins/<id>/icon` serves
any installed plugin's icon. The permission wording comes from one function (`manifest.describe_grants`), shared by
the consent prompt and the UI.

## Setup tooling (`run.py`)

New subcommands, alongside the existing `run` subcommand:

```bash
python run.py plugin add <path | git URL>[#ref]   # copy/clone into the plugins dir, validate manifest
python run.py plugin list                         # installed plugins, enabled state, what each contributes
python run.py plugin enable <id> [--yes] [--skip-models]  # consent → plugins.lock.json → pull model bundles → restart backend
python run.py plugin models <id> [--pull]         # model bundles a plugin needs; --pull fetches missing ones
python run.py plugin disable <id>                 # update lock → restart backend (its services are removed)
python run.py plugin remove <id> [--purge]        # delete files and containers; --purge also drops tt_plugin_<id>_* volumes
```

`run.py` validates manifests with the backend's own `plugins/manifest.py`, so the host and the backend can't disagree about what's valid.

- **Plugins dir:** `<repo>/plugins/` for clones (git-ignored apart from bundled examples), or `$TT_STUDIO_HOME/plugins` for the pip install. It's added to `hatch_build.py` `BUNDLE_PATHS` for the bundled examples.
- **Mount:** the base compose file bind-mounts the plugins dir read-only at `/plugins` in the backend.
- **Consent:** enable prints what the plugin gets (backend Python code, images it will pull, settings it reads) and records the answer, with the manifest hash, in `plugins.lock.json`. If a manifest changes after consent, the plugin stays disabled until it's re-enabled. `--yes` skips the prompt for automation, like `--accept-terms`.
- **Install and remove:** `plugin add` checks the plugin id before it builds any path from it and refuses sources that contain symbolic links (a link would be copied as the file it points to and could then be served as an asset). Every `plugin` command checks the id it is given. `git clone` gets `--` before the URL. `plugin remove` also clears the plugin's saved settings, secrets included, so a different plugin installed later under the same id starts empty.
- `--purge-all` / `--uninstall` also remove plugin containers and volumes.

## Security and trust

v1 plugins are **trusted code**, the same as anything else the admin installs on the host:

- A plugin's backend app runs in the backend container. That container holds the docker-control JWT secret, the persistent volume and `/dev/tenstorrent`.
- A module page runs in the app's origin with full access to its APIs.

The design therefore spends its effort on **making that trust explicit and bounded**, not on sandboxing:

- Nothing loads unless the admin enabled it, and consent is tied to the manifest hash.
- docker-control gets exact image names (not prefixes) for enabled plugins only. Plugin containers get named volumes only, no privileged mode and no devices.
- Plugin static assets are served from a read-only mount with path confinement.
- Plugins that don't need backend code (services + pages only) say so, and the consent prompt calls that out as lower risk.

Open question: should v1 allow `[backend]` at all? Pages plus services cover the 3D studio (see below). Deferring backend plugins to a later version would shrink the trust surface a lot.

## Compatibility and versioning

- `schema_version` (manifest format) and `host_api` (SDK major) are checked at load, by the backend and again by the frontend. An incompatible plugin is listed but not loaded, with the reason. `tt_studio` (core version range) is recorded but not enforced yet in the prototype.
- Consent covers the `plugin.toml` hash, not the plugin's code. Re-running `plugin add --force` with changed code but an unchanged manifest doesn't ask again. Hashing the whole plugin directory is an option if reviewers want it.
- Core keeps `host_api` 1 stable across minor releases. Breaking SDK changes bump the major version and keep the old shims for one release.

## Worked example: the 3D studio (stage 2 preview)

This checks that the design covers the motivating case, with models kept on the model path:

1. **Model path (separate work, prerequisite).** A 3D generation model (e.g. Hunyuan3D) becomes deployable as model type `mesh_generation`, through the inference-server catalog or a tt-model-manager community bundle. `community_overrides.toml` already lists the `image-to-3d` task as "No page for 3D reconstruction". Adding the type, deploying the model and holding chips all happen there.
2. **Plugin: `[[page]] studio`** with `model_types = ["mesh_generation"]`. It's a module page using `useDeployedModels("mesh_generation")`, `ModelToolbar`, `PromptComposer` and a three.js GLB viewer bundled in the plugin. Calls go through `proxyFetch(deployId, …)`: submit, poll, download the GLB. It appears in the sidebar, and in the "Open …" menu for any `mesh_generation` deployment.
3. **Plugin, optional: `[[service]] mesh-tools`**, a hardware-free container for a gallery of past generations or format conversion (GLB → OBJ/STL), stored in a named volume.

Until the model path supports `mesh_generation`, the page loads but has no models to pick from. Neither step edits core.

## Rollout

Each PR targets `dev`, is independently useful, and keeps behaviour unchanged.

| PR | Scope | Notes |
|---|---|---|
| 1. Generic deployment proxy | `/models/proxy/<deploy_id>/<path>` with streaming + tests | No dependencies. |
| 2. Plugin core | `plugins` Django app, manifest schema, registry, `/plugins/` endpoints, asset serving, Django app mounting, settings namespace, nginx `/plugins-api/`, `run.py --plugin-*`, compose mount | Plugins with backend routes and settings work; no pages yet. |
| 3. Frontend plugin host | import map + host shims, `@tt-studio/plugin-sdk`, `<PluginPage>`, route/nav merge, iframe bridge, `plugins/examples/hello-world` + Playwright spec | After `jashan/vesper-parity`, which rewrites the routes and sidebar. |
| 4. Plugin services | service launch/stop/health reusing the marketplace launcher, per-plugin service proxy, docker-control `PLUGIN_ALLOWED_IMAGES` + plugin container policy | Hardware-free by construction. |

Testing follows existing conventions: pytest next to the code for the backend (`test_*.py`, DRF `APIRequestFactory`); `tests/` for `run.py` (launcher CI); Playwright e2e for the host page loading. The backend pytest suite has no CI workflow today, so PR 2 also adds one for the `plugins` app.

## Alternatives considered

- **Module federation (`@module-federation/vite`).** It would rebuild core as a federation host with a shared-scope config. That's more tooling and version negotiation for no gain over an import map when there's one host.
- **Iframe-only plugins.** Simplest and fully isolated, but every page loses native nav, theme and shared state, and needs a message bridge for everything. Kept as a second page kind, not the default.
- **Web components.** React context doesn't cross the boundary, and Shadow DOM fights Tailwind and vesper styles.
- **Python `entry_points` (pip-installed plugins).** It doesn't fit the prebuilt backend image: the plugin would need installing *into* the container. The read-only plugins dir plus `sys.path` gets the same result without mutating the image. Pure-Python wheels could be supported later by vendoring them into the plugin dir.
- **Plugin-supplied compose overlays.** Very flexible, but it bypasses docker-control's policy and could hand containers `/dev/tenstorrent` outside the chip allocator, which is the bookkeeping drift behind #1329.
- **Letting plugins define model types and serve models.** Considered and rejected for this design: models, their types and chip allocation stay on the model path, so there is one way to bring a model up.
- **Extending the marketplace instead.** Marketplace apps are external tabs with no pages, settings or APIs. Plugin services generalise them. Folding marketplace apps into plugins is listed as an open question.

## Open questions

1. **Backend code in v1?** Allow `[backend]` Django apps, or ship pages + services first and add backend plugins once the trust model is proven?
2. **Marketplace convergence.** Should the existing marketplace apps become bundled plugins (one model for "optional containers"), and when?
3. **Distribution.** Is local path + git URL enough for v1, or do we want a curated index from the start?
4. **Sequencing with vesper-parity.** Agree with the vesper-parity owners that the frontend host lands on top of that branch, or co-design the route and nav merge into it.
5. **One-click install from the UI.** It needs a host-side installer (inference-api has no auth today) and a consent flow in the browser. Worth it, or keep installs on the host?
6. **Built-in features as plugins.** Longer term, should optional built-ins (voice agent, RAG admin, workflows) move behind the same mechanism, replacing the build-time `VITE_ENABLE_*` flags?
