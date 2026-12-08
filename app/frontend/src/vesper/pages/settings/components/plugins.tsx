// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { Link } from "react-router-dom";
import { Button } from "@tenstorrent/vesper/button";
import { ArrowRight, Grid } from "@tenstorrent/vesper/icons";
import { Typography } from "@tenstorrent/vesper/typography";
import { PLUGINS_PATH } from "@/src/routes/route-config";
import { isEnabled, usePlugins } from "@/src/plugins/api";

/** Plugins moved to their own page; this tab points there so existing links keep working. */
export function Plugins() {
  const { plugins } = usePlugins();
  const enabled = plugins.filter(isEnabled).length;
  return (
    <div className="flex flex-col gap-vesper-4 rounded-vesper-2 border border-vesper-border-tertiary p-vesper-6">
      <div className="flex items-center gap-vesper-3">
        <Grid className="w-5 h-5 text-vesper-icon-primary" />
        <Typography variant="label-md-bold" className="text-vesper-text-primary">
          Plugins
        </Typography>
      </div>
      <Typography variant="copy-sm" className="text-vesper-text-secondary">
        Installed plugins, their settings and the models they use, plus a marketplace to add more, are on the
        Plugins page.
        {plugins.length > 0 && ` ${enabled} of ${plugins.length} installed ${plugins.length === 1 ? "plugin is" : "plugins are"} enabled.`}
      </Typography>
      <div>
        <Button as={Link} to={PLUGINS_PATH} iconRight={<ArrowRight />}>
          Open Plugins
        </Button>
      </div>
    </div>
  );
}
