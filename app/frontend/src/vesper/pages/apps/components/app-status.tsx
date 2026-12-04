// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { StatusIndicator } from "@tenstorrent/vesper/status-indicator";
import { Typography } from "@tenstorrent/vesper/typography";
import type { MarketplaceApp } from "@/src/api/marketplaceApis";
import { MatrixLoader } from "@/src/vesper/components/matrix-loader";
import { STATUS_LABELS, STATUS_STATE } from "../constants";

const MONO_STATUS =
  "[&_.vesper-status-indicator-label]:font-vesper-mono [&_.vesper-status-indicator-label]:text-xs [&_.vesper-status-indicator-label]:text-vesper-text-secondary";

/** An app's status line: a loader while it is pulling or starting, else a status dot. */
export function AppStatus({ status }: { status: MarketplaceApp["status"] }) {
  if (status === "pulling" || status === "starting") {
    return (
      <Typography
        as="span"
        variant="label-xs-mono"
        className="flex items-center gap-vesper-2 text-vesper-text-secondary"
      >
        <MatrixLoader tone={status === "pulling" ? "accent" : "warning"} />
        {STATUS_LABELS[status]}
      </Typography>
    );
  }
  return (
    <StatusIndicator
      className={MONO_STATUS}
      state={STATUS_STATE[status]}
      label={STATUS_LABELS[status]}
    />
  );
}
