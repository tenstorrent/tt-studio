// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useEffect, useState } from "react";
import { Button } from "@tenstorrent/vesper/button";
import {
  ArrowDown,
  ArrowUp,
  ArrowUpRight,
  CaretRight,
  Document,
  Folder,
} from "@tenstorrent/vesper/icons";
import { Skeleton } from "@tenstorrent/vesper/skeleton";
import { Typography } from "@tenstorrent/vesper/typography";
import { cn } from "@/src/lib/utils";
import { EmptyPill } from "@/src/vesper/components/empty-pill";
import {
  LOGS_API_URL,
  filterLogsAndEmptyDirs,
  openLogInNewTab,
  parseLogFileName,
  sortLogs,
  type LogFile,
  type SortOrder,
} from "./utils";

const ROW =
  "group flex w-full items-center gap-vesper-2 rounded-vesper-2 px-vesper-2 py-vesper-2 text-left cursor-pointer transition-colors hover:bg-vesper-tint-neutral-200 focus-visible:outline-none focus-visible:shadow-vesper-focus-ring";

export default function LogsPage() {
  const [logs, setLogs] = useState<LogFile[]>([]);
  const [loading, setLoading] = useState(true);
  const [expandedDirs, setExpandedDirs] = useState<Set<string>>(new Set());
  const [sortOrder, setSortOrder] = useState<SortOrder>("desc");

  useEffect(() => {
    const fetchLogs = async () => {
      try {
        const response = await fetch(LOGS_API_URL);
        const data = await response.json();
        setLogs(sortLogs(filterLogsAndEmptyDirs(data.logs), sortOrder));
      } catch (error) {
        console.error("Error fetching logs:", error);
      } finally {
        setLoading(false);
      }
    };

    fetchLogs();
  }, [sortOrder]);

  const toggleDir = (path: string) => {
    setExpandedDirs((prev) => {
      const next = new Set(prev);
      if (next.has(path)) {
        next.delete(path);
      } else {
        next.add(path);
      }
      return next;
    });
  };

  const renderTree = (nodes: LogFile[], path = "") =>
    nodes.map((node) => {
      const currentPath = `${path}/${node.name}`;

      if (node.type === "directory") {
        const isExpanded = expandedDirs.has(currentPath);
        return (
          <li key={currentPath}>
            <button
              type="button"
              className={ROW}
              aria-expanded={isExpanded}
              onClick={() => toggleDir(currentPath)}
            >
              <CaretRight
                aria-hidden
                className={cn(
                  "h-4 w-4 shrink-0 text-vesper-icon-tertiary transition-transform duration-vesper-fast",
                  isExpanded && "rotate-90"
                )}
              />
              <Folder
                aria-hidden
                className="h-4 w-4 shrink-0 text-vesper-icon-secondary"
              />
              <Typography
                as="span"
                variant="label-md"
                className="truncate text-vesper-text-primary"
              >
                {node.name}
              </Typography>
            </button>
            {isExpanded && node.children && (
              <ul className="ml-vesper-4 mt-vesper-1 flex flex-col gap-vesper-1 border-l border-vesper-border-tertiary pl-vesper-2">
                {renderTree(node.children, currentPath)}
              </ul>
            )}
          </li>
        );
      }

      const { title, timestamp } = parseLogFileName(node.name);
      return (
        <li key={currentPath}>
          <button
            type="button"
            className={ROW}
            onClick={() => openLogInNewTab(currentPath.slice(1))}
          >
            <Document
              aria-hidden
              className="h-4 w-4 shrink-0 text-vesper-icon-secondary"
            />
            <span className="flex min-w-0 grow flex-col gap-vesper-half">
              <Typography
                as="span"
                variant="label-md"
                className="truncate text-vesper-text-primary"
              >
                {title}
              </Typography>
              {timestamp && (
                <Typography
                  as="span"
                  variant="label-xs-mono"
                  className="text-vesper-text-tertiary"
                >
                  {timestamp}
                </Typography>
              )}
            </span>
            <ArrowUpRight
              aria-hidden
              className="h-4 w-4 shrink-0 text-vesper-icon-tertiary opacity-0 transition-opacity group-hover:opacity-100 group-focus-visible:opacity-100"
            />
          </button>
        </li>
      );
    });

  return (
    <div className="min-h-full flex flex-col px-vesper-16 py-vesper-6 text-left">
      <div className="w-full max-w-4xl mx-auto flex flex-col gap-vesper-6 pt-vesper-10">
        <div className="rounded-vesper-4 bg-vesper-background-secondary p-vesper-6">
          <div className="flex items-center justify-between gap-vesper-4 pb-vesper-4 border-b border-vesper-border-secondary">
            <Typography
              as="h1"
              variant="label-lg-bold"
              className="text-vesper-text-primary"
            >
              Log Files
            </Typography>
            <Button
              type="button"
              size="sm"
              variant="subtle"
              iconRight={sortOrder === "asc" ? <ArrowUp /> : <ArrowDown />}
              aria-label={`Sort by date, ${sortOrder === "asc" ? "oldest" : "newest"} first`}
              onClick={() =>
                setSortOrder((prev) => (prev === "asc" ? "desc" : "asc"))
              }
            >
              Sort by date
            </Button>
          </div>
          <div className="pt-vesper-4">
            {loading ? (
              <div
                role="status"
                aria-label="Loading logs"
                className="flex flex-col gap-vesper-2"
              >
                {Array.from({ length: 6 }).map((_, i) => (
                  <Skeleton key={i} className="w-full" height={36} />
                ))}
              </div>
            ) : logs.length > 0 ? (
              <ul className="flex flex-col gap-vesper-1">{renderTree(logs)}</ul>
            ) : (
              <div className="flex h-72 items-center justify-center">
                <EmptyPill>No log files found</EmptyPill>
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
