// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { Admonition } from "@tenstorrent/vesper/admonition";
import { Button } from "@tenstorrent/vesper/button";
import { ArrowLeft, ArrowUpRight, Shield } from "@tenstorrent/vesper/icons";
import { Tag } from "@tenstorrent/vesper/tag";
import { Tooltip } from "@tenstorrent/vesper/tooltip";
import { Typography } from "@tenstorrent/vesper/typography";
import { cn } from "@/src/lib/utils";
import { DEPLOYMENTS_PATH } from "@/src/routes/route-config";
import { contributionsOf, isEnabled } from "@/src/plugins/api";
import type { PluginInfo, PluginModelInfo } from "@/src/plugins/types";
import { CommandBlock, ContributionTags, Muted, PluginIcon, RowList, Section, StatusTag } from "./common";
import { formatWhen, huggingFaceUrl, MODEL_INSTALL_LABEL, pluginStatusTag, SERVICE_DOT } from "./utils";
import { PluginSettingsForm } from "./settings-form";

export function PluginDetail({
  plugin,
  onBack,
  onEnable,
}: {
  plugin: PluginInfo;
  onBack(): void;
  onEnable(): void;
}) {
  const enabled = isEnabled(plugin);
  const status = pluginStatusTag(plugin);
  const models = plugin.models ?? [];
  const permissions = plugin.permissions ?? [];
  const commands = plugin.commands ?? {};
  const loaded = plugin.status === "loaded";

  return (
    <div className="flex flex-col gap-vesper-10">
      <div>
        <Button variant="ghost" size="sm" iconLeft={<ArrowLeft />} onClick={onBack} className="-ml-vesper-3">
          All plugins
        </Button>
      </div>

      {/* header */}
      <div className="flex flex-col sm:flex-row sm:items-start gap-vesper-6">
        <PluginIcon url={plugin.icon_url ?? plugin.pages[0]?.icon_url} size="lg" />
        <div className="flex flex-col gap-vesper-2 min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-vesper-3">
            <Typography variant="heading-sm" className="text-vesper-text-primary">
              {plugin.name}
            </Typography>
            <StatusTag plugin={plugin} size="md" />
          </div>
          <Typography variant="label-sm" className="text-vesper-text-tertiary">
            {[plugin.publisher, plugin.version ? `v${plugin.version}` : null, plugin.id].filter(Boolean).join(" · ")}
          </Typography>
          {plugin.description && (
            <Typography variant="copy-sm" className="text-vesper-text-secondary max-w-3xl">
              {plugin.description}
            </Typography>
          )}
          <ContributionTags contributes={contributionsOf(plugin)} className="pt-vesper-1" />
        </div>
        {!enabled && (
          <Button onClick={onEnable} className="shrink-0">
            Enable…
          </Button>
        )}
        {loaded && plugin.pages[0] && (
          <Button as={Link} to={plugin.pages[0].route} iconRight={<ArrowUpRight />} className="shrink-0">
            Open {plugin.pages.length === 1 ? plugin.pages[0].title : "plugin"}
          </Button>
        )}
      </div>

      {status.detail && (
        <Admonition variant={plugin.status === "error" ? "danger" : "warning"}>{status.detail}</Admonition>
      )}

      <div className="grid gap-vesper-10 lg:grid-cols-[minmax(0,1fr)_20rem]">
        <div className="flex flex-col gap-vesper-10 min-w-0">
          {models.length > 0 && <ModelsSection plugin={plugin} models={models} />}

          {plugin.pages.length > 0 && (
            <Section title="Pages">
              <RowList>
                {plugin.pages.map((page) => (
                  <li key={page.id} className="flex items-center gap-vesper-4 px-vesper-4 py-vesper-3">
                    <PluginIcon url={page.icon_url} size="sm" />
                    <div className="flex flex-col min-w-0 flex-1">
                      <Typography variant="label-sm" className="text-vesper-text-primary">
                        {page.title}
                      </Typography>
                      <Typography variant="label-xs-mono" className="text-vesper-text-tertiary truncate">
                        {page.route}
                        {page.nav === "sidebar" ? " · in the sidebar" : page.nav === "demo" ? " · shown for matching deployments" : ""}
                      </Typography>
                    </div>
                    <Button as={Link} to={page.route} variant="tertiary" size="sm" iconRight={<ArrowUpRight />}>
                      Open
                    </Button>
                  </li>
                ))}
              </RowList>
            </Section>
          )}

          {plugin.services.length > 0 && (
            <Section
              title="Services"
              description="Helper containers on TT-Studio's internal network. They never get Tenstorrent devices."
            >
              <RowList>
                {plugin.services.map((svc) => (
                  <li key={svc.id} className="flex items-center gap-vesper-3 px-vesper-4 py-vesper-3">
                    <span className={cn("w-2 h-2 rounded-full shrink-0", SERVICE_DOT[svc.status] ?? SERVICE_DOT.stopped)} />
                    <Typography variant="label-sm-mono" className="text-vesper-text-primary">
                      {svc.id}
                    </Typography>
                    <Typography variant="label-xs" className="text-vesper-text-tertiary capitalize">
                      {enabled ? svc.status : "not running (disabled)"}
                    </Typography>
                    {svc.message && (
                      <Typography variant="copy-xs" className="text-vesper-text-secondary truncate min-w-0">
                        {svc.message}
                      </Typography>
                    )}
                  </li>
                ))}
              </RowList>
            </Section>
          )}

          {plugin.settings.length > 0 && (
            <Section title="Settings">
              {loaded ? (
                <PluginSettingsForm plugin={plugin} />
              ) : (
                <Muted>Settings are available once the plugin is enabled and loaded.</Muted>
              )}
            </Section>
          )}
        </div>

        {/* side column */}
        <aside className="flex flex-col gap-vesper-10 min-w-0">
          <Section title="About">
            <dl className="flex flex-col gap-vesper-3 rounded-vesper-2 border border-vesper-border-tertiary p-vesper-4">
              <Fact label="Version">{plugin.version ?? "—"}</Fact>
              <Fact label="Publisher">{plugin.publisher ?? "—"}</Fact>
              <Fact label="Plugin API">{plugin.host_api ?? "—"}</Fact>
              {plugin.license && <Fact label="Licence">{plugin.license}</Fact>}
              <Fact label="Enabled">{enabled ? formatWhen(plugin.enabled_at) ?? "Yes" : "No"}</Fact>
              {plugin.homepage && (
                <Fact label="Homepage">
                  <a
                    href={plugin.homepage}
                    target="_blank"
                    rel="noreferrer"
                    className="text-vesper-text-link-default hover:underline break-all"
                  >
                    {plugin.homepage.replace(/^https?:\/\//, "")}
                  </a>
                </Fact>
              )}
              {(plugin.tags ?? []).length > 0 && (
                <Fact label="Tags">
                  <span className="flex flex-wrap gap-vesper-1 justify-end">
                    {plugin.tags!.map((t) => (
                      <Tag key={t} size="sm">
                        {t}
                      </Tag>
                    ))}
                  </span>
                </Fact>
              )}
            </dl>
          </Section>

          {permissions.length > 0 && (
            <Section title="Permissions" description={enabled ? "Granted when it was enabled." : "Granted if you enable it."}>
              <ul className="flex flex-col gap-vesper-3 rounded-vesper-2 border border-vesper-border-tertiary p-vesper-4">
                {permissions.map((p) => (
                  <li key={p} className="flex items-start gap-vesper-2">
                    <Shield className="w-4 h-4 mt-px shrink-0 text-vesper-icon-secondary" />
                    <Typography variant="copy-xs" className="text-vesper-text-secondary">
                      {p}
                    </Typography>
                  </li>
                ))}
              </ul>
            </Section>
          )}

          <Section title="Manage" description="Run on the TT-Studio host. Changes restart the backend.">
            <div className="flex flex-col gap-vesper-3">
              {!enabled && commands.enable && <ManageCommand label="Enable" command={commands.enable} />}
              {models.length > 0 && commands.pull_models && (
                <ManageCommand label="Pull its models again" command={commands.pull_models} />
              )}
              {enabled && commands.disable && <ManageCommand label="Disable" command={commands.disable} />}
              {commands.remove && <ManageCommand label="Remove" command={commands.remove} />}
              {!commands.disable && !commands.remove && !commands.enable && (
                <Muted>Use `python run.py plugin --help` on the host.</Muted>
              )}
            </div>
          </Section>
        </aside>
      </div>
    </div>
  );
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex items-start justify-between gap-vesper-4">
      <Typography as="dt" variant="label-xs" className="text-vesper-text-tertiary shrink-0">
        {label}
      </Typography>
      <Typography as="dd" variant="label-xs" className="text-vesper-text-primary text-right min-w-0">
        {children}
      </Typography>
    </div>
  );
}

function ManageCommand({ label, command }: { label: string; command: string }) {
  return (
    <div className="flex flex-col gap-vesper-1">
      <Typography variant="label-xs" className="text-vesper-text-secondary">
        {label}
      </Typography>
      <CommandBlock commands={[command]} />
    </div>
  );
}

function ModelsSection({ plugin, models }: { plugin: PluginInfo; models: PluginModelInfo[] }) {
  return (
    <Section
      title="Models"
      description="tt-model-manager bundles this plugin uses, pulled when it is enabled unless marked manual. Deploy them from Deployments."
    >
      <RowList>
        {models.map((m) => {
          const install = m.install ? MODEL_INSTALL_LABEL[m.install.status] : null;
          const deployments = m.deployments ?? [];
          return (
            <li key={m.id} className="flex flex-col gap-vesper-3 px-vesper-4 py-vesper-4">
              <div className="flex flex-col gap-vesper-2 min-w-0">
                <a
                  href={huggingFaceUrl(m.repo)}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-vesper-1 self-start max-w-full font-mono text-[13px] text-vesper-text-link-default hover:underline"
                >
                  <span className="truncate">{m.repo}</span>
                  <ArrowUpRight className="w-3 h-3 shrink-0" />
                </a>
                <div className="flex flex-wrap items-center gap-vesper-2">
                  <Tag size="sm" variant={m.required ? "accent-subtle" : "default"}>
                    {m.required ? "Required" : "Optional"}
                  </Tag>
                  {m.model_type && <Tag size="sm">{m.model_type}</Tag>}
                  {m.size_hint && <Tag size="sm">{m.size_hint}</Tag>}
                  {m.pull === "manual" && (
                    <Tooltip content="Not pulled automatically when the plugin is enabled." maxWidth={280}>
                      <Tag size="sm" variant="warning-subtle">
                        Manual pull
                      </Tag>
                    </Tooltip>
                  )}
                  {install &&
                    (m.install?.detail ? (
                      <Tooltip content={m.install.detail} maxWidth={360}>
                        <Tag size="sm" variant={install.variant}>
                          {install.label}
                        </Tag>
                      </Tooltip>
                    ) : (
                      <Tag size="sm" variant={install.variant}>
                        {install.label}
                      </Tag>
                    ))}
                </div>
                {m.description && <Muted>{m.description}</Muted>}
              </div>
              <div className="flex flex-col gap-vesper-1">
                {m.install && (m.install.detail || m.install.at) && (
                  <Muted>
                    {m.install.detail}
                    {m.install.detail && m.install.at ? " · " : ""}
                    {m.install.at ? `Checked ${formatWhen(m.install.at)}` : ""}
                  </Muted>
                )}
                {deployments.length > 0 ? (
                  <div className="flex flex-wrap items-center gap-vesper-2">
                    <span className={cn("w-2 h-2 rounded-full", SERVICE_DOT.running)} />
                    <Typography variant="label-xs" className="text-vesper-text-secondary">
                      Deployed:
                    </Typography>
                    {deployments.map((d) => (
                      <Link
                        key={d.deploy_id}
                        to={DEPLOYMENTS_PATH}
                        className="font-mono text-[12px] text-vesper-text-link-default hover:underline"
                      >
                        {d.model_name ?? d.deploy_id.slice(0, 12)}
                        {d.status ? ` (${d.status})` : ""}
                      </Link>
                    ))}
                  </div>
                ) : (
                  <Typography variant="label-xs" className="text-vesper-text-tertiary">
                    Not deployed.{" "}
                    <Link to={DEPLOYMENTS_PATH} className="text-vesper-text-link-default hover:underline">
                      Go to Deployments
                    </Link>
                    {m.required && isEnabled(plugin) ? ` · ${plugin.name} needs it to generate.` : ""}
                  </Typography>
                )}
              </div>
            </li>
          );
        })}
      </RowList>
    </Section>
  );
}
