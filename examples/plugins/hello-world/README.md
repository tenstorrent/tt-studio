# Hello World plugin

A reference TT-Studio plugin that exercises each plugin feature: a page, a
backend route, a service and settings. See
[dev-docs/plugin-system-design.md](../../../dev-docs/plugin-system-design.md).

## Web page (`web/`)

`web/src/index.tsx` is the page: an ES module whose default export is a React
component. TT-Studio loads `web/dist/index.js` (the manifest's `[[page]] entry`)
and renders it inside its own layout at `/plugins/hello-world`.

The page shows:

- the plugin's info and the current theme (`usePlugin`, `useTheme`)
- its settings (`usePluginSettings`); edit them under **Settings → Plugins**
- deployed chat models, with the standard model picker (`useDeployedModels("chat")`, `ModelToolbar`)
- a call to its own backend route (`pluginFetch("hello/")`)
- a call to its `echo` service (`serviceFetch("echo", "/")`)

It imports only `react`, `react/jsx-runtime` and `@tt-studio/plugin-sdk`, all
provided by TT-Studio at runtime, so the built page is about 4 KB. Styles use
vesper CSS variables, since core's Tailwind build only contains core's classes.

### Rebuild

`web/dist/index.js` is committed so the example works without a build step.
After editing the page:

```bash
cd examples/plugins/hello-world/web
npm install
npm run build
```
