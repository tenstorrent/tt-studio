// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import type { UserConfig } from "vite";

/** Specifiers the TT-Studio host provides through its import map. */
export declare const SHARED_MODULES: string[];

export declare function ttStudioPluginPreset(options?: {
  /** Page module entry. @default "src/index.tsx" */
  entry?: string;
  /** @default "dist" */
  outDir?: string;
  /** @default "index.js" */
  fileName?: string;
}): UserConfig;
