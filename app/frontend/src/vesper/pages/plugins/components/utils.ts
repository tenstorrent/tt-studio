// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import type { TagVariant } from "@tenstorrent/vesper/tag";
import { isEnabled } from "@/src/plugins/api";
import type { PluginContributions, PluginInfo, PluginModelInstallStatus } from "@/src/plugins/types";

export function pluginStatusTag(plugin: PluginInfo): { label: string; variant: TagVariant; detail: string | null } {
  if (plugin.status === "error") return { label: "Error", variant: "danger-subtle", detail: plugin.error };
  if (plugin.status === "changed")
    return {
      label: "Changed since enabled",
      variant: "warning-subtle",
      detail: plugin.error ?? "Its plugin.toml changed after it was enabled, so it isn't loaded until it's enabled again.",
    };
  if (!isEnabled(plugin) || plugin.status === "disabled")
    return { label: "Disabled", variant: "default", detail: null };
  return { label: "Enabled", variant: "success-subtle", detail: null };
}

export const MODEL_INSTALL_LABEL: Record<PluginModelInstallStatus, { label: string; variant: TagVariant }> = {
  installed: { label: "Installed", variant: "success-subtle" },
  failed: { label: "Install failed", variant: "danger-subtle" },
  not_installed: { label: "Not installed", variant: "warning-subtle" },
  skipped: { label: "Skipped", variant: "default" },
};

export const SERVICE_DOT: Record<string, string> = {
  running: "bg-vesper-background-success-base",
  starting: "bg-vesper-background-warning-base animate-pulse",
  error: "bg-vesper-background-error-base",
  stopped: "bg-vesper-tint-neutral-400",
};

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

export function contributionLabels(c: PluginContributions): string[] {
  const out: string[] = [];
  if (c.pages) out.push(plural(c.pages, "page"));
  if (c.services) out.push(plural(c.services, "service"));
  if (c.models) out.push(plural(c.models, "model"));
  if (c.settings) out.push(plural(c.settings, "setting"));
  if (c.backend) out.push("Backend code");
  return out;
}

export function formatWhen(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

export function huggingFaceUrl(repo: string): string {
  return `https://huggingface.co/${repo}`;
}
