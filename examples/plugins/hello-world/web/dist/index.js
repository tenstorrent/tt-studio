import { jsxs as n, jsx as e, Fragment as m } from "react/jsx-runtime";
import { useState as h } from "react";
import { usePlugin as f, usePluginSettings as b, useDeployedModels as x, useTheme as S, ModelToolbar as k, toast as g } from "@tt-studio/plugin-sdk";
const P = {
  border: "1px solid var(--vesper-color-border-tertiary)",
  background: "var(--vesper-color-background-secondary)",
  borderRadius: 8,
  padding: 16,
  display: "flex",
  flexDirection: "column",
  gap: 8
}, i = { color: "var(--vesper-color-text-secondary)" }, v = {
  margin: 0,
  padding: 8,
  borderRadius: 6,
  background: "var(--vesper-color-background-primary)",
  overflowX: "auto",
  fontSize: 12
}, T = {
  alignSelf: "flex-start",
  padding: "6px 12px",
  borderRadius: 6,
  border: "1px solid var(--vesper-color-border-tertiary)",
  background: "var(--vesper-color-background-primary)",
  color: "var(--vesper-color-text-primary)",
  cursor: "pointer"
};
function c({ title: t, children: s }) {
  return /* @__PURE__ */ n("section", { style: P, children: [
    /* @__PURE__ */ e("h3", { style: { margin: 0, fontSize: 16, fontWeight: 600 }, children: t }),
    s
  ] });
}
function y({
  label: t,
  run: s
}) {
  const [d, l] = h(null), [r, a] = h(!1);
  return /* @__PURE__ */ n(m, { children: [
    /* @__PURE__ */ e("button", { type: "button", style: T, onClick: async () => {
      a(!0);
      try {
        const o = await s(), u = await o.text();
        let p = u;
        try {
          p = JSON.stringify(JSON.parse(u), null, 2);
        } catch {
        }
        l(`HTTP ${o.status}
${p}`), o.ok || g({ variant: "warning", content: `${t}: HTTP ${o.status}` });
      } catch (o) {
        l(String(o)), g({ variant: "danger", content: `${t} failed` });
      } finally {
        a(!1);
      }
    }, disabled: r, children: r ? "…" : t }),
    d !== null && /* @__PURE__ */ e("pre", { style: v, children: d })
  ] });
}
function F({ plugin: t }) {
  const { pluginFetch: s, serviceFetch: d } = f(), l = b(), r = x("chat"), { resolved: a } = S();
  return /* @__PURE__ */ n(
    "div",
    {
      style: {
        padding: 32,
        display: "flex",
        flexDirection: "column",
        gap: 16,
        textAlign: "left",
        color: "var(--vesper-color-text-primary)"
      },
      children: [
        /* @__PURE__ */ n(c, { title: `${t.name} v${t.version}`, children: [
          /* @__PURE__ */ e("span", { style: i, children: t.description }),
          /* @__PURE__ */ n("span", { style: i, children: [
            "Plugin id ",
            /* @__PURE__ */ e("code", { children: t.id }),
            " · theme ",
            a
          ] })
        ] }),
        /* @__PURE__ */ n(c, { title: "Settings", children: [
          l.isLoading ? /* @__PURE__ */ e("span", { style: i, children: "Loading…" }) : /* @__PURE__ */ e("pre", { style: v, children: JSON.stringify(
            { values: l.values, secretsSet: l.secretsSet },
            null,
            2
          ) }),
          /* @__PURE__ */ e("span", { style: i, children: "Edit these under Settings → Plugins." })
        ] }),
        /* @__PURE__ */ n(c, { title: "Deployed chat models", children: [
          /* @__PURE__ */ e(
            k,
            {
              models: r.models,
              isLoading: r.isLoading,
              value: r.selected?.id ?? null,
              onChange: r.setSelectedId,
              emptyText: "No chat model is ready."
            }
          ),
          r.selected && /* @__PURE__ */ n("span", { style: i, children: [
            "Selected: ",
            r.selected.modelName,
            " (",
            /* @__PURE__ */ e("code", { children: r.selected.id }),
            ")"
          ] })
        ] }),
        /* @__PURE__ */ e(c, { title: "Plugin backend", children: /* @__PURE__ */ e(y, { label: "GET api/hello/", run: () => s("hello/") }) }),
        /* @__PURE__ */ e(c, { title: "Plugin service", children: /* @__PURE__ */ e(y, { label: "GET svc/echo/", run: () => d("echo", "/") }) })
      ]
    }
  );
}
export {
  F as default
};
