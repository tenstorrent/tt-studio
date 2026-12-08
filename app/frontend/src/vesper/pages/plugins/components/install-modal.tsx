// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { Admonition } from "@tenstorrent/vesper/admonition";
import { Button } from "@tenstorrent/vesper/button";
import { Shield } from "@tenstorrent/vesper/icons";
import { Modal } from "@tenstorrent/vesper/modal";
import { Tag } from "@tenstorrent/vesper/tag";
import { Typography } from "@tenstorrent/vesper/typography";
import type { PluginContributions, PluginModelInfo } from "@/src/plugins/types";
import { CommandBlock, ContributionTags, Muted, PluginIcon, RowList } from "./common";
import { huggingFaceUrl } from "./utils";

export interface InstallTarget {
  /** "install" from the marketplace, or "enable" an installed plugin */
  mode: "install" | "enable";
  id: string;
  name: string;
  publisher?: string | null;
  version?: string | null;
  icon?: string | null;
  iconUrl?: string | null;
  contributes?: PluginContributions | null;
  permissions: string[];
  models: PluginModelInfo[];
  commands: string[];
}

/**
 * What installing (or enabling) a plugin involves, and the host commands that do it. Plugins are installed on the
 * TT-Studio host, not from the browser: enabling is the admin's consent, recorded where the backend can't change it.
 */
export function InstallModal({ target, onClose }: { target: InstallTarget | null; onClose(): void }) {
  const open = target !== null;
  const verb = target?.mode === "enable" ? "Enable" : "Install";
  const required = target?.models.filter((m) => m.required) ?? [];
  const optional = target?.models.filter((m) => !m.required) ?? [];

  return (
    <Modal
      open={open}
      onOpenChange={(next) => {
        if (!next) onClose();
      }}
      title={target ? `${verb} ${target.name}` : verb}
      description="Run these commands on the TT-Studio host. Enabling restarts the backend; reload this page afterwards."
      width={640}
      className="text-left"
    >
      {target && (
        <div className="flex flex-col gap-vesper-6 pt-vesper-2">
          <div className="flex items-center gap-vesper-4">
            <PluginIcon url={target.iconUrl} name={target.icon} />
            <div className="flex flex-col gap-vesper-1 min-w-0">
              <Typography variant="label-md-bold" className="text-vesper-text-primary">
                {target.name}
              </Typography>
              <Typography variant="label-xs" className="text-vesper-text-tertiary">
                {[target.publisher, target.version ? `v${target.version}` : null, target.id]
                  .filter(Boolean)
                  .join(" · ")}
              </Typography>
            </div>
          </div>

          {target.contributes && <ContributionTags contributes={target.contributes} />}

          {target.permissions.length > 0 && (
            <div className="flex flex-col gap-vesper-2">
              <Typography variant="label-sm-bold" className="text-vesper-text-primary">
                What it gets
              </Typography>
              <ul className="flex flex-col gap-vesper-2">
                {target.permissions.map((p) => (
                  <li key={p} className="flex items-start gap-vesper-2">
                    <Shield className="w-4 h-4 mt-px shrink-0 text-vesper-icon-secondary" />
                    <Typography variant="copy-xs" className="text-vesper-text-secondary">
                      {p}
                    </Typography>
                  </li>
                ))}
              </ul>
            </div>
          )}

          {target.models.length > 0 && (
            <div className="flex flex-col gap-vesper-2">
              <Typography variant="label-sm-bold" className="text-vesper-text-primary">
                Models it will pull
              </Typography>
              <Muted>
                Downloaded with tt-model-manager during {target.mode === "enable" ? "enable" : "install"}. Deploy
                them from Deployments when you want to use them.
              </Muted>
              <RowList>
                {[...required, ...optional].map((m) => (
                  <li key={m.id} className="flex flex-col gap-vesper-1 px-vesper-4 py-vesper-3">
                    <div className="flex flex-wrap items-center gap-vesper-2">
                      <a
                        href={huggingFaceUrl(m.repo)}
                        target="_blank"
                        rel="noreferrer"
                        className="font-mono text-[13px] text-vesper-text-link-default hover:underline break-all"
                      >
                        {m.repo}
                      </a>
                      <Tag size="sm" variant={m.required ? "accent-subtle" : "default"}>
                        {m.required ? "Required" : "Optional"}
                      </Tag>
                      {m.size_hint && (
                        <Tag size="sm" variant="default">
                          {m.size_hint}
                        </Tag>
                      )}
                      {m.pull === "manual" && (
                        <Tag size="sm" variant="warning-subtle">
                          Manual pull
                        </Tag>
                      )}
                    </div>
                    {m.description && <Muted>{m.description}</Muted>}
                  </li>
                ))}
              </RowList>
            </div>
          )}

          <div className="flex flex-col gap-vesper-2">
            <Typography variant="label-sm-bold" className="text-vesper-text-primary">
              On the TT-Studio host
            </Typography>
            <CommandBlock commands={target.commands} />
            <Muted>
              {target.mode === "enable"
                ? "You'll be asked to confirm what the plugin gets."
                : "Installing copies the plugin; enabling asks you to confirm what it gets, pulls its models and restarts the backend."}
            </Muted>
          </div>

          {target.permissions.some((p) => /python code/i.test(p)) && (
            <Admonition variant="warning" size="sm" subtle>
              This plugin runs its own code inside the TT-Studio backend. Only enable plugins you trust.
            </Admonition>
          )}
        </div>
      )}
      <div className="flex justify-end mt-vesper-6">
        <Button size="lg" variant="tertiary" onClick={onClose}>
          Done
        </Button>
      </div>
    </Modal>
  );
}
