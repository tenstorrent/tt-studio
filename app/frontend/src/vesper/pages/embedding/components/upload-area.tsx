// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useDropzone } from "react-dropzone";
import { IconButton } from "@tenstorrent/vesper/icon-button";
import {
  Close,
  ErrorSolid,
  Spinner,
  SuccessSolid,
  Upload,
} from "@tenstorrent/vesper/icons";
import { ProgressBar } from "@tenstorrent/vesper/progress-bar";
import { addToast } from "@tenstorrent/vesper/toast";
import { Typography } from "@tenstorrent/vesper/typography";
import { cn } from "@/src/lib/utils";
import { formatFileSize } from "@/src/vesper/utils/format";
import { ACCEPTED_FILES } from "@/src/vesper/pages/knowledge-base/hooks";

export interface UploadItem {
  id: string;
  file: File;
  status: "loading" | "success" | "error";
  /** 0-100 while loading */
  progress?: number;
  statusText?: string;
  errorMessage?: string;
}

/** Drop documents here to embed them into the selected collection. */
export function UploadArea({
  items,
  onFiles,
  onRemove,
}: {
  items: UploadItem[];
  onFiles(files: File[]): void;
  onRemove(id: string): void;
}) {
  const { getRootProps, getInputProps, isDragActive } = useDropzone({
    accept: ACCEPTED_FILES,
    onDropAccepted: onFiles,
    onDropRejected: (rejections) =>
      addToast({
        variant: "warning",
        content: `Unsupported file type: ${rejections.map((r) => r.file.name).join(", ")}`,
        timeout: 6000,
      }),
  });

  return (
    <div className="flex flex-col gap-vesper-4">
      <div
        {...getRootProps()}
        className={cn(
          "flex flex-col items-center gap-vesper-4 px-vesper-6 py-vesper-8 rounded-vesper-4 border border-dashed text-center cursor-pointer",
          "bg-vesper-background-secondary transition-colors duration-vesper-fast",
          "focus-visible:outline-none focus-visible:shadow-vesper-focus-ring",
          isDragActive
            ? "border-vesper-border-accent-base bg-vesper-background-accent-subtle"
            : "border-vesper-border-primary hover:border-vesper-border-strong"
        )}
      >
        <input {...getInputProps()} aria-label="Upload documents" />
        <span className="w-8 h-8 flex items-center justify-center rounded-vesper-1 bg-vesper-tint-neutral-300">
          <Upload className="w-5 h-5 text-vesper-icon-primary" aria-hidden />
        </span>
        <div className="flex flex-col gap-vesper-2">
          <Typography variant="copy-lg" className="text-vesper-text-primary">
            {isDragActive
              ? "Drop to embed these files"
              : "Drag and drop or click to upload"}
          </Typography>
          <Typography variant="copy-xs" className="text-vesper-text-secondary">
            PDF, DOCX, TXT, Markdown, HTML, CSV, JSON, YAML or source files.
            Each one is chunked and embedded with the selected model.
          </Typography>
        </div>
      </div>

      {items.length > 0 && (
        <ul className="flex flex-col">
          {items.map((item) => (
            <li
              key={item.id}
              className="flex items-center gap-vesper-4 py-vesper-3 border-b border-vesper-border-tertiary last:border-b-0"
            >
              <div className="flex-1 min-w-0 flex flex-col gap-vesper-1">
                <Typography
                  variant="copy-sm"
                  className="truncate text-vesper-text-primary"
                >
                  {item.file.name}
                </Typography>
                <Typography
                  variant="copy-xs"
                  className={cn(
                    "truncate",
                    item.status === "error"
                      ? "text-vesper-text-error"
                      : "text-vesper-text-secondary"
                  )}
                >
                  {item.status === "error"
                    ? item.errorMessage
                    : `${formatFileSize(item.file.size)}${item.statusText ? ` · ${item.statusText}` : ""}`}
                </Typography>
                {item.status === "loading" && (
                  <ProgressBar
                    size="sm"
                    animated
                    value={item.progress ?? 0}
                    aria-label={`Embedding ${item.file.name}`}
                  />
                )}
              </div>
              {item.status === "loading" && (
                <Spinner className="w-5 h-5 animate-spin text-vesper-icon-tertiary" />
              )}
              {item.status === "success" && (
                <SuccessSolid className="w-5 h-5 text-vesper-icon-success" />
              )}
              {item.status === "error" && (
                <ErrorSolid className="w-5 h-5 text-vesper-icon-error" />
              )}
              {item.status !== "loading" && (
                <IconButton
                  type="button"
                  size="xs"
                  variant="ghost"
                  icon={<Close />}
                  aria-label={`Dismiss ${item.file.name}`}
                  onClick={() => onRemove(item.id)}
                />
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
