// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { Admonition } from "@tenstorrent/vesper/admonition";
import { Button } from "@tenstorrent/vesper/button";
import { IconButton } from "@tenstorrent/vesper/icon-button";
import {
  ArrowUpRight,
  Link as LinkIcon,
  Stop,
  WarningSolid,
} from "@tenstorrent/vesper/icons";
import { ProgressBar } from "@tenstorrent/vesper/progress-bar";
import { Snippet } from "@tenstorrent/vesper/snippet";
import { Tag } from "@tenstorrent/vesper/tag";
import { TextButton } from "@tenstorrent/vesper/text-button";
import { Tooltip } from "@tenstorrent/vesper/tooltip";
import { Typography } from "@tenstorrent/vesper/typography";
import type { MarketplaceApp } from "@/src/api/marketplaceApis";
import { cn } from "@/src/lib/utils";
import { useAppReachable } from "@/src/hooks/useAppReachable";
import {
  COMPANIONS,
  formatBytes,
  NATIVE_CHOICE,
  type CompanionChoices,
  type CompanionKind,
  type CompanionModels,
} from "../constants";
import { AppLogo } from "./app-logo";
import { AppStatus } from "./app-status";
import { CompanionModelPicker } from "./companion-model-picker";

// A value a user has to read in full (and a URL or key has no spaces to break
// at), so it wraps instead of scrolling sideways.
const WRAPPING_SNIPPET =
  "w-full [&_.vesper-snippet-code]:whitespace-pre-wrap! [&_.vesper-snippet-code]:break-words";

function Documentation({ app }: { app: MarketplaceApp }) {
  return (
    <TextButton
      as="a"
      size="sm"
      variant="subtle"
      href={app.docs_url}
      target="_blank"
      rel="noreferrer"
      iconRight={<ArrowUpRight />}
      className="self-start"
    >
      Documentation
    </TextButton>
  );
}

/** What a running app was started with, for pasting into its own settings. */
function Connection({
  connection,
}: {
  connection: NonNullable<MarketplaceApp["connection"]>;
}) {
  const rows: [string, string][] = [
    ["Base URL", connection.base_url],
    ["API key", connection.api_key],
    ...(connection.model
      ? [["Model", connection.model] as [string, string]]
      : []),
  ];
  return (
    <dl className="flex flex-col gap-vesper-3 p-vesper-3 rounded-vesper-1 bg-vesper-tint-neutral-100">
      {rows.map(([label, value]) => (
        <div key={label} className="flex flex-col gap-vesper-1">
          <Typography
            as="dt"
            variant="label-xs"
            className="text-vesper-text-tertiary"
          >
            {label}
          </Typography>
          <dd>
            <Snippet className={WRAPPING_SNIPPET}>{value}</Snippet>
          </dd>
        </div>
      ))}
    </dl>
  );
}

export function AppCard({
  app,
  url,
  disabled,
  models,
  choices,
  onChoiceChange,
  onLaunch,
  onStop,
  onConnect,
}: {
  app: MarketplaceApp;
  /** Where the running app can be opened from this browser */
  url: string | null;
  /** A launch or stop is in flight, or the gateway isn't set up */
  disabled: boolean;
  models: CompanionModels;
  choices: CompanionChoices;
  onChoiceChange(kind: CompanionKind, value: string): void;
  onLaunch(): void;
  onStop(): void;
  onConnect(): void;
}) {
  const busy = app.status === "pulling" || app.status === "starting";
  const running = app.status === "running";
  const failed = app.status === "error";
  const guide = app.kind === "guide";
  // A guide app is installed by the user, so nothing but its own page answering
  // says it is there: the same probe, asked whenever it names a page.
  const reachable = useAppReachable(running || guide ? url : null);
  const installed = guide && reachable === "reachable";
  // Only a real decision when at least one matching model is deployed;
  // otherwise native is the only option and asking is pointless.
  const pickers = running
    ? []
    : COMPANIONS.filter(
        ({ kind, flag }) => app[flag] && models[kind].length > 0
      );
  const progress =
    app.progress && app.progress.total_bytes > 0 ? app.progress : null;

  return (
    <div
      className={cn(
        "h-full flex flex-col gap-vesper-5 p-vesper-4 rounded-vesper-2 border bg-vesper-background-primary transition-colors duration-vesper-fast",
        // a launched app is the one thing here the user is likely to act on
        running || installed
          ? "border-vesper-border-success-base bg-vesper-background-success-subtle"
          : failed
            ? "border-vesper-border-error-subtle"
            : "border-vesper-border-secondary hover:border-vesper-border-strong"
      )}
    >
      <div className="flex items-start gap-vesper-3">
        <AppLogo app={app} />
        <div className="min-w-0 flex-1 flex flex-col gap-vesper-1">
          <Typography
            as="h3"
            variant="label-lg-bold"
            className="truncate text-vesper-text-primary"
          >
            {app.name}
          </Typography>
          <AppStatus status={installed ? "running" : app.status} />
        </div>
        <Tag size="sm" className="shrink-0">
          {app.category}
        </Tag>
      </div>

      <Typography variant="copy-sm" className="text-vesper-text-secondary">
        {app.tagline}
      </Typography>

      <div className="mt-auto flex flex-col gap-vesper-4">
        {busy && (
          <div className="flex flex-col gap-vesper-3">
            {app.message && (
              <Typography
                variant="copy-xs"
                className="text-vesper-text-secondary"
              >
                {app.message}
              </Typography>
            )}
            {progress && (
              <>
                <ProgressBar
                  size="sm"
                  value={
                    (progress.downloaded_bytes / progress.total_bytes) * 100
                  }
                  aria-label={`${app.name} download progress`}
                />
                <Typography
                  variant="label-xs-mono"
                  className="text-vesper-text-tertiary"
                >
                  {formatBytes(progress.downloaded_bytes)} of{" "}
                  {formatBytes(progress.total_bytes)}
                </Typography>
              </>
            )}
          </div>
        )}

        {failed && (
          <Admonition variant="danger" size="sm" subtle>
            {app.message}
          </Admonition>
        )}

        {running && reachable === "unreachable" && (
          <Admonition variant="warning" size="sm" subtle>
            <span className="flex flex-col gap-vesper-2">
              <strong>Port {app.host_port} isn&apos;t reachable</strong>
              <span>
                The app is running on the TT-Studio machine, but your browser
                can&apos;t reach that port. If TT-Studio is remote, forward it:
              </span>
              <Snippet className={WRAPPING_SNIPPET}>
                {`ssh -L ${app.host_port}:localhost:${app.host_port} <user>@<tt-studio-host>`}
              </Snippet>
            </span>
          </Admonition>
        )}

        {running && app.first_run_note && (
          <Typography variant="copy-xs" className="text-vesper-text-tertiary">
            {app.first_run_note}
          </Typography>
        )}

        {running && app.connection && (
          <Connection connection={app.connection} />
        )}

        {guide ? (
          <div className="flex gap-vesper-2">
            {installed && (
              <Button
                as="a"
                className="flex-1"
                href={url ?? "#"}
                target="_blank"
                rel="noreferrer"
                iconRight={<ArrowUpRight />}
              >
                Open
              </Button>
            )}
            <Button
              type="button"
              variant="tertiary"
              className={installed ? undefined : "w-full"}
              iconLeft={<LinkIcon />}
              onClick={onConnect}
            >
              {/* an app with a page of its own is set up, not pointed at the gateway */}
              {url ? "Set up" : "Connect"}
            </Button>
          </div>
        ) : running ? (
          <div className="flex gap-vesper-2">
            <Button
              as="a"
              className="flex-1"
              href={url ?? "#"}
              target="_blank"
              rel="noreferrer"
              iconRight={<ArrowUpRight />}
            >
              Open
            </Button>
            <Tooltip content={`Stop ${app.name}`} side="top">
              <IconButton
                type="button"
                variant="tertiary"
                icon={<Stop />}
                aria-label={`Stop ${app.name}`}
                disabled={disabled}
                onClick={onStop}
              />
            </Tooltip>
          </div>
        ) : (
          <div className="flex flex-col gap-vesper-3">
            {pickers.map(({ kind, label, nativeLabel }) => (
              <CompanionModelPicker
                key={kind}
                label={label}
                nativeLabel={nativeLabel}
                models={models[kind]}
                value={choices[kind] ?? NATIVE_CHOICE}
                onChange={(value) => onChoiceChange(kind, value)}
              />
            ))}
            <Button
              type="button"
              className="w-full"
              onClick={onLaunch}
              disabled={disabled || busy || !!app.blocked_reason}
              title={app.blocked_reason ?? undefined}
            >
              {failed ? "Retry" : "Launch"}
            </Button>
            {app.blocked_reason && (
              <Typography
                variant="copy-xs"
                className="flex items-start gap-vesper-2 text-vesper-text-warning"
              >
                <WarningSolid className="w-4 h-4 shrink-0 text-vesper-icon-warning" />
                <span>{app.blocked_reason}</span>
              </Typography>
            )}
          </div>
        )}

        <Documentation app={app} />
      </div>
    </div>
  );
}
