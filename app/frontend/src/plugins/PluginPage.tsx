// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useEffect, useRef, useState, type ComponentType } from "react";
import { Typography } from "@tenstorrent/vesper/typography";
import { getErrorMessage } from "@/src/utils/errors";
import { PluginContext } from "./context";
import { useTheme } from "./sdk";
import type { PluginInfo, PluginPageInfo, PluginPageProps } from "./types";

type PageModule = { default?: ComponentType<PluginPageProps> };

// One import per entry URL for the lifetime of the tab; the browser caches the
// module anyway, this just avoids a loading flash when revisiting the page.
const moduleCache = new Map<string, Promise<PageModule>>();

function loadModule(url: string): Promise<PageModule> {
  let pending = moduleCache.get(url);
  if (!pending) {
    pending = import(/* @vite-ignore */ url) as Promise<PageModule>;
    // let a failed import be retried on the next visit
    pending.catch(() => moduleCache.delete(url));
    moduleCache.set(url, pending);
  }
  return pending;
}

function Message({ title, detail }: { title: string; detail?: string }) {
  return (
    <div className="p-vesper-8 flex flex-col gap-vesper-2 text-left">
      <Typography variant="heading-sm" as="h2">
        {title}
      </Typography>
      {detail && (
        <Typography
          variant="copy-sm"
          className="text-vesper-text-secondary whitespace-pre-wrap"
        >
          {detail}
        </Typography>
      )}
    </div>
  );
}

function ModulePage({
  plugin,
  page,
}: {
  plugin: PluginInfo;
  page: PluginPageInfo;
}) {
  const [state, setState] = useState<
    | { status: "loading" }
    | { status: "ready"; Component: ComponentType<PluginPageProps> }
    | { status: "error"; message: string }
  >({ status: "loading" });

  useEffect(() => {
    let cancelled = false;
    setState({ status: "loading" });
    loadModule(page.entry_url)
      .then((mod) => {
        if (cancelled) return;
        if (typeof mod.default !== "function") {
          setState({
            status: "error",
            message: `${page.entry_url} has no default export to render.`,
          });
          return;
        }
        setState({ status: "ready", Component: mod.default });
      })
      .catch((e) => {
        if (!cancelled)
          setState({ status: "error", message: getErrorMessage(e) });
      });
    return () => {
      cancelled = true;
    };
  }, [page.entry_url]);

  if (state.status === "loading") return <Message title="Loading…" />;
  if (state.status === "error") {
    return (
      <Message
        title={`${plugin.name} could not be loaded`}
        detail={state.message}
      />
    );
  }
  const { Component } = state;
  return <Component plugin={plugin} page={page} />;
}

function IframePage({ page }: { page: PluginPageInfo }) {
  const ref = useRef<HTMLIFrameElement>(null);
  const { resolved } = useTheme();

  // host -> iframe: the theme, on load and whenever it changes
  const postTheme = () =>
    ref.current?.contentWindow?.postMessage(
      { type: "tt-studio:theme", theme: resolved },
      window.location.origin
    );
  useEffect(postTheme);

  return (
    <iframe
      ref={ref}
      src={page.entry_url}
      title={page.title}
      onLoad={postTheme}
      className="w-full h-full border-0 block"
    />
  );
}

/** Renders one plugin page inside the normal layout and error boundary. */
export function PluginPage({
  plugin,
  page,
}: {
  plugin: PluginInfo;
  page: PluginPageInfo;
}) {
  return (
    <PluginContext.Provider value={{ plugin, page }}>
      {page.kind === "iframe" ? (
        <IframePage page={page} />
      ) : (
        <ModulePage plugin={plugin} page={page} />
      )}
    </PluginContext.Provider>
  );
}
