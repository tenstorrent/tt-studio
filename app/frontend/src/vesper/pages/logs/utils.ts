// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

/** The logs API; a file is read at `${LOGS_API_URL}<encoded path>/` */
export const LOGS_API_URL = "/logs-api/";

export interface LogFile {
  name: string;
  type: "file" | "directory";
  children?: LogFile[];
}

export type SortOrder = "asc" | "desc";

/** Keep only log files (by name) and the directories that still hold one. */
export function filterLogsAndEmptyDirs(nodes: LogFile[]): LogFile[] {
  return nodes.filter((node) => {
    if (node.type === "directory") {
      node.children = filterLogsAndEmptyDirs(node.children || []);
      return node.children.length > 0;
    }
    return node.name.toLowerCase().includes("log");
  });
}

function extractDateFromFileName(fileName: string) {
  // matches the 'YYYY-MM-DD-HH_MM_SS' format in log file names
  const match = fileName.match(
    /(\d{4})-(\d{2})-(\d{2})-(\d{2})_(\d{2})_(\d{2})/
  );
  if (match) {
    const [year, month, day, hour, minute, second] = match.slice(1).map(Number);
    return new Date(year, month - 1, day, hour, minute, second);
  }
  return null;
}

/** By the date in the file name, or by name when either has none. */
export function sortLogs(nodes: LogFile[], sortOrder: SortOrder): LogFile[] {
  return [...nodes].sort((a, b) => {
    const dateA = extractDateFromFileName(a.name);
    const dateB = extractDateFromFileName(b.name);

    if (!dateA || !dateB) {
      return sortOrder === "asc"
        ? a.name.localeCompare(b.name)
        : b.name.localeCompare(a.name);
    }

    return sortOrder === "asc"
      ? dateA.getTime() - dateB.getTime()
      : dateB.getTime() - dateA.getTime();
  });
}

/** `<date>_<time>_<rest>` -> the name and the time it was written. */
export function parseLogFileName(name: string): {
  title: string;
  timestamp?: string;
} {
  const parts = name.split("_");
  if (parts.length > 2) {
    const date = parts[0];
    const time = parts[1].replace(/-/g, ":");
    return { title: parts.slice(2).join("_"), timestamp: `${date} ${time}` };
  }
  return { title: name };
}

/** Open a log file's contents in a new tab. */
export function openLogInNewTab(logName: string) {
  const logUrl = `${LOGS_API_URL}${encodeURIComponent(logName)}/`;
  window.open(logUrl, "_blank", "noopener,noreferrer");
}
