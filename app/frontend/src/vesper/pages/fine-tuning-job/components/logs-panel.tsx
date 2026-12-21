// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useCallback, useEffect, useRef, useState } from "react";
import { Checkbox } from "@tenstorrent/vesper/checkbox";
import { Typography } from "@tenstorrent/vesper/typography";
import type { TrainingLogEntry } from "@/src/api/trainingApi";
import { cn } from "@/src/lib/utils";

/** The colour a log entry's level is written in. */
function levelClassName(level?: string): string {
  const l = (level ?? "").toLowerCase();
  if (l === "error") return "text-vesper-text-error";
  if (l === "warning" || l === "warn") return "text-vesper-text-warning";
  if (l === "eval" || l === "validation") return "text-vesper-text-info";
  if (l === "checkpoint") return "text-vesper-text-brand-purple";
  return "text-vesper-text-secondary";
}

function formatLogTime(value: number | string): string {
  const date =
    typeof value === "number"
      ? new Date(value < 1e12 ? value * 1000 : value)
      : new Date(value);
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleTimeString();
}

/** The job's log, newest at the bottom, following new entries until you scroll up. */
export function LogsPanel({ logs }: { logs: TrainingLogEntry[] }) {
  const logsContainerRef = useRef<HTMLDivElement>(null);
  const [autoScroll, setAutoScroll] = useState(true);

  // Keep the logs pinned to the bottom only while auto-scroll is enabled.
  // Scroll the container itself (not scrollIntoView) so the page doesn't jump.
  useEffect(() => {
    if (autoScroll && logsContainerRef.current) {
      const el = logsContainerRef.current;
      el.scrollTop = el.scrollHeight;
    }
  }, [logs, autoScroll]);

  // When the user scrolls up, pause auto-scroll so they can read earlier logs;
  // re-enable it once they scroll back to the bottom.
  const handleLogsScroll = useCallback(() => {
    const el = logsContainerRef.current;
    if (!el) return;
    const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
    setAutoScroll(atBottom);
  }, []);

  return (
    <section className="flex flex-col gap-vesper-4 rounded-vesper-4 bg-vesper-background-secondary p-vesper-6">
      <div className="flex items-center justify-between gap-vesper-4">
        <Typography
          as="h3"
          variant="heading-xs"
          className="text-vesper-text-primary"
        >
          Logs
        </Typography>
        <Checkbox
          size="sm"
          text="Auto-scroll"
          checked={autoScroll}
          onChange={(e) => setAutoScroll(e.target.checked)}
        />
      </div>
      <div
        ref={logsContainerRef}
        onScroll={handleLogsScroll}
        role="log"
        aria-label="Fine-tuning job log"
        className="max-h-[400px] overflow-auto rounded-vesper-2 border border-vesper-border-tertiary bg-vesper-background-primary p-vesper-4 font-vesper-mono text-xs leading-vesper-relaxed"
      >
        {logs.length === 0 ? (
          <Typography
            variant="label-sm-mono"
            className="text-vesper-text-tertiary"
          >
            No logs yet.
          </Typography>
        ) : (
          logs.map((entry, i) => {
            const level = entry.level ?? entry.type ?? "info";
            return (
              <div key={i} className="flex gap-vesper-3">
                <span className="w-[11ch] shrink-0 text-vesper-text-tertiary">
                  {formatLogTime(entry.timestamp)}
                </span>
                <span
                  className={cn(
                    "w-[11ch] shrink-0 uppercase",
                    levelClassName(level)
                  )}
                >
                  {level}
                </span>
                <span className="min-w-0 whitespace-pre-wrap break-words text-vesper-text-primary">
                  {entry.message}
                </span>
              </div>
            );
          })
        )}
      </div>
    </section>
  );
}
