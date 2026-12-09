// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { Admonition } from "@tenstorrent/vesper/admonition";
import { Button } from "@tenstorrent/vesper/button";
import { Add } from "@tenstorrent/vesper/icons";
import { Skeleton } from "@tenstorrent/vesper/skeleton";
import { Typography } from "@tenstorrent/vesper/typography";
import { cn } from "@/src/lib/utils";
import { contributionsOf, isEnabled } from "@/src/plugins/api";
import type { PluginInfo } from "@/src/plugins/types";
import { getErrorMessage } from "@/src/utils/errors";
import { ContributionTags, PluginIcon, StatusTag } from "./common";
import { SERVICE_DOT } from "./utils";

export function InstalledPlugins({
  plugins,
  loading,
  error,
  onOpen,
  onBrowse,
}: {
  plugins: PluginInfo[];
  loading: boolean;
  error: unknown;
  onOpen(id: string): void;
  onBrowse(): void;
}) {
  if (loading) {
    return (
      <div className="grid grid-cols-[repeat(auto-fill,minmax(min(20rem,100%),1fr))] gap-vesper-6">
        {Array.from({ length: 3 }).map((_, i) => (
          <Skeleton key={i} height={168} className="rounded-vesper-2" />
        ))}
      </div>
    );
  }
  if (error) {
    return (
      <Admonition variant="danger">
        Couldn't load plugins: {getErrorMessage(error)}. Check that the backend is running and try again.
      </Admonition>
    );
  }
  if (plugins.length === 0) {
    return (
      <div className="flex flex-col items-center justify-center gap-vesper-4 py-vesper-24 text-center">
        <PluginIcon size="lg" />
        <div className="flex flex-col gap-vesper-1">
          <Typography variant="heading-xs" className="text-vesper-text-primary">
            No plugins installed
          </Typography>
          <Typography variant="copy-sm" className="text-vesper-text-tertiary max-w-md">
            Plugins add pages, tools and services to TT-Studio. Browse the marketplace to find one.
          </Typography>
        </div>
        <Button iconLeft={<Add />} onClick={onBrowse}>
          Browse plugins
        </Button>
      </div>
    );
  }

  // enabled first, then by name
  const sorted = [...plugins].sort(
    (a, b) => Number(isEnabled(b)) - Number(isEnabled(a)) || a.name.localeCompare(b.name)
  );
  return (
    <ul className="grid grid-cols-[repeat(auto-fill,minmax(min(20rem,100%),1fr))] gap-vesper-6">
      {sorted.map((plugin) => (
        <li key={plugin.id}>
          <PluginCard plugin={plugin} onOpen={() => onOpen(plugin.id)} />
        </li>
      ))}
    </ul>
  );
}

function PluginCard({ plugin, onOpen }: { plugin: PluginInfo; onOpen(): void }) {
  const enabled = isEnabled(plugin);
  const services = plugin.services;
  const unhealthy = services.filter((s) => s.status === "error").length;
  const models = plugin.models ?? [];
  const missingModels = models.filter((m) => m.required && m.install && m.install.status !== "installed").length;
  return (
    <button
      type="button"
      onClick={onOpen}
      className={cn(
        "w-full h-full flex flex-col gap-vesper-5 p-vesper-5 text-left rounded-vesper-2 border",
        "border-vesper-border-tertiary bg-vesper-tint-neutral-100 transition-colors duration-vesper-fast",
        "hover:bg-vesper-tint-neutral-200 hover:border-vesper-border-secondary cursor-pointer",
        "focus-visible:outline-none focus-visible:shadow-vesper-focus-ring",
        !enabled && "opacity-80"
      )}
    >
      <div className="flex items-start gap-vesper-4 w-full min-w-0">
        <PluginIcon url={plugin.icon_url ?? plugin.pages[0]?.icon_url} />
        <div className="flex flex-col gap-vesper-1 min-w-0 flex-1">
          <div className="flex items-start justify-between gap-vesper-2">
            <Typography as="span" variant="label-md-bold" className="text-vesper-text-primary truncate">
              {plugin.name}
            </Typography>
            <StatusTag plugin={plugin} />
          </div>
          <Typography as="span" variant="label-xs" className="text-vesper-text-tertiary truncate">
            {[plugin.publisher, plugin.version ? `v${plugin.version}` : null].filter(Boolean).join(" · ") || plugin.id}
          </Typography>
        </div>
      </div>
      {plugin.description && (
        <Typography variant="copy-xs" className="text-vesper-text-secondary line-clamp-2">
          {plugin.description}
        </Typography>
      )}
      <div className="mt-auto flex flex-col gap-vesper-3 w-full">
        <ContributionTags contributes={contributionsOf(plugin)} />
        {enabled && (services.length > 0 || missingModels > 0) && (
          <div className="flex flex-wrap items-center gap-x-vesper-4 gap-y-vesper-1">
            {services.length > 0 && (
              <span className="inline-flex items-center gap-vesper-2">
                <span
                  className={cn(
                    "w-2 h-2 rounded-full",
                    unhealthy
                      ? SERVICE_DOT.error
                      : services.some((s) => s.status === "starting")
                        ? SERVICE_DOT.starting
                        : services.every((s) => s.status === "running")
                          ? SERVICE_DOT.running
                          : SERVICE_DOT.stopped
                  )}
                />
                <Typography as="span" variant="label-xs" className="text-vesper-text-tertiary">
                  {unhealthy
                    ? `${unhealthy} service${unhealthy === 1 ? "" : "s"} failing`
                    : services.every((s) => s.status === "running")
                      ? "Services running"
                      : "Services starting"}
                </Typography>
              </span>
            )}
            {missingModels > 0 && (
              <Typography as="span" variant="label-xs" className="text-vesper-text-warning">
                {missingModels} required model{missingModels === 1 ? "" : "s"} not installed
              </Typography>
            )}
          </div>
        )}
      </div>
    </button>
  );
}
