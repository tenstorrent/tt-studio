// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

// Out-of-tree plugins install @tt-studio/plugin-sdk and import
// "@tt-studio/plugin-sdk/vite"; this in-repo example uses the source directly.
import { ttStudioPluginPreset } from "../../../../app/frontend/packages/plugin-sdk/vite-preset.js";

export default ttStudioPluginPreset({ entry: "src/index.tsx" });
