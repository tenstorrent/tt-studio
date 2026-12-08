// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useMemo, useState } from "react";
import { Admonition } from "@tenstorrent/vesper/admonition";
import { Button } from "@tenstorrent/vesper/button";
import { Chip } from "@tenstorrent/vesper/chip";
import { Add, Checkmark, Folder, Search } from "@tenstorrent/vesper/icons";
import { Skeleton } from "@tenstorrent/vesper/skeleton";
import { Tag } from "@tenstorrent/vesper/tag";
import { TextInput } from "@tenstorrent/vesper/text-input";
import { Tooltip } from "@tenstorrent/vesper/tooltip";
import { Typography } from "@tenstorrent/vesper/typography";
import { EmptyPill } from "@/src/vesper/components/empty-pill";
import { cn } from "@/src/lib/utils";
import type { PluginCatalogEntry } from "@/src/plugins/types";
import { getErrorMessage } from "@/src/utils/errors";
import { ContributionTags, PluginIcon } from "./common";

export function Marketplace({
  entries,
  loading,
  error,
  onInstall,
  onOpenInstalled,
  onAddFromSource,
}: {
  entries: PluginCatalogEntry[];
  loading: boolean;
  error: unknown;
  onInstall(entry: PluginCatalogEntry): void;
  onOpenInstalled(id: string): void;
  onAddFromSource(): void;
}) {
  const [query, setQuery] = useState("");
  const [tag, setTag] = useState<string | null>(null);

  const tags = useMemo(
    () => [...new Set(entries.flatMap((e) => e.tags ?? []))].sort((a, b) => a.localeCompare(b)),
    [entries]
  );
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return entries
      .filter((e) => !tag || (e.tags ?? []).includes(tag))
      .filter(
        (e) =>
          !q ||
          [e.name, e.description, e.publisher ?? "", e.id, ...(e.tags ?? [])].some((s) => s.toLowerCase().includes(q))
      )
      .sort((a, b) => Number(b.available) - Number(a.available) || a.name.localeCompare(b.name));
  }, [entries, query, tag]);

  return (
    <div className="flex flex-col gap-vesper-6">
      <div className="flex flex-col md:flex-row md:items-center gap-vesper-4">
        <div className="md:w-80">
          <TextInput
            type="search"
            placeholder="Search plugins"
            iconLeft={<Search />}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            aria-label="Search plugins"
          />
        </div>
        {tags.length > 0 && (
          <div className="flex flex-wrap gap-vesper-2">
            <Chip size="sm" selected={tag === null} onChange={() => setTag(null)}>
              All
            </Chip>
            {tags.map((t) => (
              <Chip key={t} size="sm" selected={tag === t} onChange={(sel) => setTag(sel ? t : null)}>
                {t}
              </Chip>
            ))}
          </div>
        )}
      </div>

      {loading && (
        <div className="grid grid-cols-[repeat(auto-fill,minmax(min(20rem,100%),1fr))] gap-vesper-6">
          {Array.from({ length: 6 }).map((_, i) => (
            <Skeleton key={i} height={208} className="rounded-vesper-2" />
          ))}
        </div>
      )}

      {!loading && !!error && (
        <Admonition variant="danger">Couldn't load the plugin catalog: {getErrorMessage(error)}</Admonition>
      )}

      {!loading && !error && (
        <ul className="grid grid-cols-[repeat(auto-fill,minmax(min(20rem,100%),1fr))] gap-vesper-6">
          {filtered.map((entry) => (
            <li key={entry.id}>
              <CatalogCard entry={entry} onInstall={() => onInstall(entry)} onOpen={() => onOpenInstalled(entry.id)} />
            </li>
          ))}
          <li>
            <button
              type="button"
              onClick={onAddFromSource}
              className={cn(
                "w-full h-full min-h-48 flex flex-col items-center justify-center gap-vesper-3 p-vesper-6 text-center rounded-vesper-2",
                "border border-dashed border-vesper-border-secondary text-vesper-text-secondary",
                "hover:bg-vesper-tint-neutral-200 hover:text-vesper-text-primary transition-colors duration-vesper-fast",
                "focus-visible:outline-none focus-visible:shadow-vesper-focus-ring"
              )}
            >
              <Folder className="w-6 h-6" />
              <Typography as="span" variant="label-md-bold">
                Add from a path or git URL
              </Typography>
              <Typography as="span" variant="copy-xs" className="text-vesper-text-tertiary max-w-xs">
                Install a plugin that isn't listed here: your own, or one shared as a git repository.
              </Typography>
            </button>
          </li>
        </ul>
      )}

      {!loading && !error && filtered.length === 0 && entries.length > 0 && (
        <div className="flex justify-center py-vesper-4">
          <EmptyPill>No plugins match</EmptyPill>
        </div>
      )}

      {!loading && !error && (
        <Typography variant="label-xs" className="text-vesper-text-tertiary">
          The marketplace lists plugins known to this TT-Studio. Plugins run trusted code: install only what you trust.
        </Typography>
      )}
    </div>
  );
}

function CatalogCard({
  entry,
  onInstall,
  onOpen,
}: {
  entry: PluginCatalogEntry;
  onInstall(): void;
  onOpen(): void;
}) {
  const modelCount = entry.models?.length ?? 0;
  return (
    <article
      className={cn(
        "w-full h-full flex flex-col gap-vesper-5 p-vesper-5 rounded-vesper-2 border border-vesper-border-tertiary bg-vesper-tint-neutral-100",
        !entry.available && "opacity-70"
      )}
    >
      <div className="flex items-start gap-vesper-4 min-w-0">
        <PluginIcon url={entry.icon_url} name={entry.icon} />
        <div className="flex flex-col gap-vesper-1 min-w-0 flex-1">
          <div className="flex items-center gap-vesper-2 min-w-0">
            <Typography as="span" variant="label-md-bold" className="text-vesper-text-primary truncate">
              {entry.name}
            </Typography>
            {entry.verified && (
              <Tooltip content="Published by Tenstorrent">
                <span className="inline-flex text-vesper-icon-accent" aria-label="Verified">
                  <Checkmark className="w-4 h-4" />
                </span>
              </Tooltip>
            )}
          </div>
          <Typography as="span" variant="label-xs" className="text-vesper-text-tertiary truncate">
            {[entry.publisher, entry.version ? `v${entry.version}` : null].filter(Boolean).join(" · ") || entry.id}
          </Typography>
        </div>
      </div>
      <Typography variant="copy-xs" className="text-vesper-text-secondary line-clamp-3">
        {entry.description}
      </Typography>
      <div className="mt-auto flex flex-col gap-vesper-4">
        {entry.contributes && <ContributionTags contributes={entry.contributes} />}
        <div className="flex items-center justify-between gap-vesper-3">
          <div className="flex flex-wrap gap-vesper-1 min-w-0">
            {(entry.tags ?? []).slice(0, 3).map((t) => (
              <Tag key={t} size="sm" variant="default">
                {t}
              </Tag>
            ))}
          </div>
          <CardAction entry={entry} modelCount={modelCount} onInstall={onInstall} onOpen={onOpen} />
        </div>
      </div>
    </article>
  );
}

function CardAction({
  entry,
  modelCount,
  onInstall,
  onOpen,
}: {
  entry: PluginCatalogEntry;
  modelCount: number;
  onInstall(): void;
  onOpen(): void;
}) {
  if (!entry.available) {
    return (
      <Tag size="md" variant="default" className="shrink-0">
        Coming soon
      </Tag>
    );
  }
  if (entry.installed && entry.enabled) {
    return (
      <Button size="sm" variant="tertiary" iconLeft={<Checkmark />} onClick={onOpen} className="shrink-0">
        Installed
      </Button>
    );
  }
  if (entry.installed) {
    return (
      <Button size="sm" variant="subtle" onClick={onInstall} className="shrink-0">
        Enable…
      </Button>
    );
  }
  return (
    <Tooltip
      content={modelCount ? `Also pulls ${modelCount} model${modelCount === 1 ? "" : "s"}` : "Install on the host"}
    >
      <Button size="sm" iconLeft={<Add />} onClick={onInstall} className="shrink-0">
        Install
      </Button>
    </Tooltip>
  );
}
