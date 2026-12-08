// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { Admonition } from "@tenstorrent/vesper/admonition";
import { Button } from "@tenstorrent/vesper/button";
import { Add } from "@tenstorrent/vesper/icons";
import { Modal } from "@tenstorrent/vesper/modal";
import { Toggle } from "@tenstorrent/vesper/toggle";
import { Typography } from "@tenstorrent/vesper/typography";
import { usePluginCatalog, usePluginsAdmin } from "@/src/plugins/api";
import type { PluginCatalogEntry, PluginInfo } from "@/src/plugins/types";
import { CommandBlock, Muted } from "./components/common";
import { PluginDetail } from "./components/detail";
import { InstalledPlugins } from "./components/installed";
import { InstallModal, type InstallTarget } from "./components/install-modal";
import { Marketplace } from "./components/marketplace";

type Tab = "installed" | "marketplace";

const ADD_FROM_SOURCE = [
  "python run.py plugin add <path | git URL>[#branch-or-tag]",
  "python run.py plugin enable <plugin-id>",
];

function catalogTarget(entry: PluginCatalogEntry): InstallTarget {
  return {
    mode: entry.installed ? "enable" : "install",
    id: entry.id,
    name: entry.name,
    publisher: entry.publisher,
    version: entry.version,
    icon: entry.icon,
    iconUrl: entry.icon_url,
    contributes: entry.contributes,
    permissions: entry.permissions ?? [],
    models: entry.models ?? [],
    commands: entry.installed
      ? entry.install_commands.filter((c) => /plugin enable/.test(c)).concat()
      : entry.install_commands,
  };
}

function enableTarget(plugin: PluginInfo): InstallTarget {
  return {
    mode: "enable",
    id: plugin.id,
    name: plugin.name,
    publisher: plugin.publisher,
    version: plugin.version,
    iconUrl: plugin.icon_url ?? plugin.pages[0]?.icon_url,
    contributes: plugin.contributes,
    permissions: plugin.permissions ?? [],
    models: plugin.models ?? [],
    commands: [plugin.commands?.enable ?? `python run.py plugin enable ${plugin.id}`],
  };
}

/** Installed plugins, their details and settings, and a marketplace to add more. */
export default function PluginsPage() {
  const [params, setParams] = useSearchParams();
  const tab: Tab = params.get("tab") === "marketplace" ? "marketplace" : "installed";
  const selectedId = params.get("id");

  const plugins = usePluginsAdmin();
  const catalog = usePluginCatalog();
  const [installTarget, setInstallTarget] = useState<InstallTarget | null>(null);
  const [addFromSource, setAddFromSource] = useState(false);

  const installed = useMemo(() => plugins.data ?? [], [plugins.data]);
  const selected = selectedId ? installed.find((p) => p.id === selectedId) : undefined;

  const go = (next: { tab?: Tab; id?: string | null }) => {
    const p = new URLSearchParams();
    const t = next.tab ?? tab;
    if (t === "marketplace") p.set("tab", "marketplace");
    if (next.id) p.set("id", next.id);
    setParams(p);
  };

  const body = selectedId ? (
    selected ? (
      <PluginDetail
        plugin={selected}
        onBack={() => go({ tab: "installed", id: null })}
        onEnable={() => setInstallTarget(enableTarget(selected))}
      />
    ) : plugins.isPending ? null : (
      <div className="flex flex-col gap-vesper-4">
        <Admonition variant="warning">
          No installed plugin is called “{selectedId}”. It may have been removed.
        </Admonition>
        <div>
          <Button variant="tertiary" onClick={() => go({ tab: "installed", id: null })}>
            All plugins
          </Button>
        </div>
      </div>
    )
  ) : (
    <div className="flex flex-col gap-vesper-8">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-vesper-4">
        <Toggle
          options={[
            { value: "installed", text: installed.length ? `Installed (${installed.length})` : "Installed" },
            { value: "marketplace", text: "Marketplace" },
          ]}
          value={tab}
          onValueChange={(value) => go({ tab: value as Tab, id: null })}
        />
        <div className="flex items-center gap-vesper-3">
          <Button variant="tertiary" onClick={() => setAddFromSource(true)}>
            From a path or git URL…
          </Button>
          <Button iconLeft={<Add />} onClick={() => go({ tab: "marketplace", id: null })}>
            Add plugin
          </Button>
        </div>
      </div>
      {tab === "installed" ? (
        <InstalledPlugins
          plugins={installed}
          loading={plugins.isPending}
          error={plugins.error}
          onOpen={(id) => go({ id })}
          onBrowse={() => go({ tab: "marketplace", id: null })}
        />
      ) : (
        <Marketplace
          entries={catalog.data ?? []}
          loading={catalog.isPending}
          error={catalog.error}
          onInstall={(entry) => setInstallTarget(catalogTarget(entry))}
          onOpenInstalled={(id) => go({ tab: "installed", id })}
          onAddFromSource={() => setAddFromSource(true)}
        />
      )}
    </div>
  );

  return (
    <div className="w-full max-w-6xl mx-auto px-vesper-4 sm:px-vesper-10 py-vesper-10 text-left">
      {body}
      <InstallModal target={installTarget} onClose={() => setInstallTarget(null)} />
      <Modal
        open={addFromSource}
        onOpenChange={setAddFromSource}
        title="Add a plugin from a path or git URL"
        description="Run on the TT-Studio host. Enabling restarts the backend; reload this page afterwards."
        width={600}
        className="text-left"
      >
        <div className="flex flex-col gap-vesper-4 pt-vesper-2">
          <CommandBlock commands={ADD_FROM_SOURCE} />
          <Muted>
            A plugin is a folder with a <code>plugin.toml</code>. <code>plugin add</code> copies and checks it;{" "}
            <code>plugin enable</code> shows what it will be granted, asks you to confirm, pulls the models its
            manifest lists, and restarts the backend.
          </Muted>
          <Typography variant="label-xs" className="text-vesper-text-tertiary">
            Other commands: <code>plugin list</code>, <code>plugin disable &lt;id&gt;</code>,{" "}
            <code>plugin remove &lt;id&gt;</code>.
          </Typography>
        </div>
        <div className="flex justify-end mt-vesper-6">
          <Button size="lg" variant="tertiary" onClick={() => setAddFromSource(false)}>
            Done
          </Button>
        </div>
      </Modal>
    </div>
  );
}
