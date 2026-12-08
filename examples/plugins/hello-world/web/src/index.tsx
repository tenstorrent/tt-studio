// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

/**
 * Hello World: a TT-Studio plugin page that exercises each part of the SDK.
 * The default export is the page; TT-Studio renders it inside its layout.
 */

import { useState, type CSSProperties, type ReactNode } from "react";
import {
  ModelToolbar,
  toast,
  useDeployedModels,
  usePlugin,
  usePluginSettings,
  useTheme,
  type PluginPageProps,
} from "@tt-studio/plugin-sdk";

// Core's Tailwind build only has core's classes, so style with vesper's CSS
// variables instead.
const card: CSSProperties = {
  border: "1px solid var(--vesper-color-border-tertiary)",
  background: "var(--vesper-color-background-secondary)",
  borderRadius: 8,
  padding: 16,
  display: "flex",
  flexDirection: "column",
  gap: 8,
};
const muted: CSSProperties = { color: "var(--vesper-color-text-secondary)" };
const pre: CSSProperties = {
  margin: 0,
  padding: 8,
  borderRadius: 6,
  background: "var(--vesper-color-background-primary)",
  overflowX: "auto",
  fontSize: 12,
};
const button: CSSProperties = {
  alignSelf: "flex-start",
  padding: "6px 12px",
  borderRadius: 6,
  border: "1px solid var(--vesper-color-border-tertiary)",
  background: "var(--vesper-color-background-primary)",
  color: "var(--vesper-color-text-primary)",
  cursor: "pointer",
};

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section style={card}>
      <h3 style={{ margin: 0, fontSize: 16, fontWeight: 600 }}>{title}</h3>
      {children}
    </section>
  );
}

/** A button that fetches something and shows the result. */
function FetchDemo({
  label,
  run,
}: {
  label: string;
  run: () => Promise<Response>;
}) {
  const [result, setResult] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const onClick = async () => {
    setBusy(true);
    try {
      const res = await run();
      const text = await res.text();
      let body = text;
      try {
        body = JSON.stringify(JSON.parse(text), null, 2);
      } catch {
        // not JSON; show as-is
      }
      setResult(`HTTP ${res.status}\n${body}`);
      if (!res.ok) toast({ variant: "warning", content: `${label}: HTTP ${res.status}` });
    } catch (e) {
      setResult(String(e));
      toast({ variant: "danger", content: `${label} failed` });
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <button type="button" style={button} onClick={onClick} disabled={busy}>
        {busy ? "…" : label}
      </button>
      {result !== null && <pre style={pre}>{result}</pre>}
    </>
  );
}

export default function HelloWorldPage({ plugin }: PluginPageProps) {
  const { pluginFetch, serviceFetch } = usePlugin();
  const settings = usePluginSettings();
  const chat = useDeployedModels("chat");
  const { resolved } = useTheme();

  return (
    <div
      style={{
        padding: 32,
        display: "flex",
        flexDirection: "column",
        gap: 16,
        textAlign: "left",
        color: "var(--vesper-color-text-primary)",
      }}
    >
      <Section title={`${plugin.name} v${plugin.version}`}>
        <span style={muted}>{plugin.description}</span>
        <span style={muted}>
          Plugin id <code>{plugin.id}</code> · theme {resolved}
        </span>
      </Section>

      <Section title="Settings">
        {settings.isLoading ? (
          <span style={muted}>Loading…</span>
        ) : (
          <pre style={pre}>
            {JSON.stringify(
              { values: settings.values, secretsSet: settings.secretsSet },
              null,
              2
            )}
          </pre>
        )}
        <span style={muted}>Edit these under Settings → Plugins.</span>
      </Section>

      <Section title="Deployed chat models">
        <ModelToolbar
          models={chat.models}
          isLoading={chat.isLoading}
          value={chat.selected?.id ?? null}
          onChange={chat.setSelectedId}
          emptyText="No chat model is ready."
        />
        {chat.selected && (
          <span style={muted}>
            Selected: {chat.selected.modelName} (<code>{chat.selected.id}</code>)
          </span>
        )}
      </Section>

      <Section title="Plugin backend">
        <FetchDemo label="GET api/hello/" run={() => pluginFetch("hello/")} />
      </Section>

      <Section title="Plugin service">
        <FetchDemo label="GET svc/echo/" run={() => serviceFetch("echo", "/")} />
      </Section>
    </div>
  );
}
