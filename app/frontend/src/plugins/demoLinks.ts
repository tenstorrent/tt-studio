// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import type { DemoLink } from "@/src/vesper/types";
import { pluginPagesForModelType } from "./api";
import type { PluginInfo } from "./types";

/**
 * A deployment's built-in demo links, plus the plugin pages that work with its
 * model type (as "Open <title>" entries on the deployments page).
 */
export function withPluginDemos(
  demos: DemoLink[],
  modelType: string | null | undefined,
  plugins: PluginInfo[]
): DemoLink[] {
  const extra = pluginPagesForModelType(plugins, modelType)
    .filter(({ page }) => !demos.some((d) => d.href === page.route))
    .map(({ page }) => ({
      label: page.title,
      href: page.route,
      modelType: modelType ?? "",
    }));
  return extra.length ? [...demos, ...extra] : demos;
}
