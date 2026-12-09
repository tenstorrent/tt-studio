// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { StatusIndicator } from "@tenstorrent/vesper/status-indicator";
import { cn } from "@/src/lib/utils";
import { JOB_STATUS } from "../utils";

const MONO_STATUS =
  "[&_.vesper-status-indicator-label]:font-vesper-mono [&_.vesper-status-indicator-label]:text-xs";

/** A training job's status as a dot and a label. */
export function JobStatus({
  status,
  className,
}: {
  status: string;
  className?: string;
}) {
  const config = JOB_STATUS[status] ?? JOB_STATUS.queued;
  return (
    <StatusIndicator
      className={cn(MONO_STATUS, className)}
      state={config.state}
      label={config.label}
      animated={config.animated}
    />
  );
}
