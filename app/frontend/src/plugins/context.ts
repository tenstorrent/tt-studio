// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { createContext } from "react";
import type { PluginInfo, PluginPageInfo } from "./types";

/** The plugin page being rendered; set by <PluginPage>, read by the SDK hooks. */
export const PluginContext = createContext<{
  plugin: PluginInfo;
  page: PluginPageInfo;
} | null>(null);
