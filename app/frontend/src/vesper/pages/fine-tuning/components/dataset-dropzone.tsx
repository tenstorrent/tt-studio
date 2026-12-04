// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useCallback } from "react";
import { useDropzone } from "react-dropzone";
import { Button } from "@tenstorrent/vesper/button";
import { Close, Document, Upload } from "@tenstorrent/vesper/icons";
import { Typography } from "@tenstorrent/vesper/typography";
import { cn } from "@/src/lib/utils";
import { formatFileSize } from "@/src/vesper/utils/format";

/** Picks one dataset file by drag and drop or browsing. */
export function DatasetDropzone({
  file,
  onFileSelected,
  onClear,
  disabled = false,
}: {
  /** The file picked so far, if any (the parent owns it) */
  file: File | null;
  onFileSelected(file: File): void;
  onClear(): void;
  /** Disabled while a file is being read or parsed */
  disabled?: boolean;
}) {
  const onDrop = useCallback(
    (accepted: File[]) => {
      const next = accepted[0];
      if (next) onFileSelected(next);
    },
    [onFileSelected]
  );

  const { getRootProps, getInputProps, isDragActive, open } = useDropzone({
    onDrop,
    multiple: false,
    disabled,
    noClick: true,
    noKeyboard: true,
    accept: {
      "application/json": [".json"],
      "application/jsonl": [".jsonl"],
    },
  });

  if (file) {
    return (
      <div className="flex items-center justify-between gap-vesper-4 rounded-vesper-2 border border-vesper-border-secondary bg-vesper-background-primary px-vesper-4 py-vesper-3">
        <div className="flex min-w-0 items-center gap-vesper-3">
          <Document className="w-5 h-5 shrink-0 text-vesper-icon-accent" />
          <div className="min-w-0 flex flex-col gap-vesper-1">
            <Typography
              variant="copy-sm"
              className="truncate text-vesper-text-primary"
            >
              {file.name}
            </Typography>
            <Typography
              variant="copy-xs"
              className="text-vesper-text-secondary"
            >
              {formatFileSize(file.size)}
            </Typography>
          </div>
        </div>
        <Button
          type="button"
          size="sm"
          variant="ghost"
          iconLeft={<Close />}
          onClick={onClear}
          disabled={disabled}
        >
          Remove
        </Button>
      </div>
    );
  }

  return (
    <div
      {...getRootProps()}
      className={cn(
        "flex flex-col items-center gap-vesper-4 px-vesper-6 py-vesper-10 rounded-vesper-4 border border-dashed text-center",
        "bg-vesper-background-primary transition-colors duration-vesper-fast",
        isDragActive
          ? "border-vesper-border-accent-base bg-vesper-background-accent-subtle"
          : "border-vesper-border-primary",
        disabled
          ? "cursor-not-allowed opacity-60"
          : "cursor-pointer hover:border-vesper-border-strong"
      )}
      onClick={() => {
        if (!disabled) open();
      }}
    >
      <input {...getInputProps()} aria-label="Upload a dataset file" />
      <span className="w-8 h-8 flex items-center justify-center rounded-vesper-1 bg-vesper-tint-neutral-300">
        <Upload className="w-5 h-5 text-vesper-icon-primary" aria-hidden />
      </span>
      <div className="flex flex-col gap-vesper-2">
        <Typography variant="copy-lg" className="text-vesper-text-primary">
          {isDragActive
            ? "Drop the dataset file here"
            : "Drag and drop or click to upload"}
        </Typography>
        <Typography variant="copy-xs" className="text-vesper-text-secondary">
          A JSON array of objects, or JSON Lines (.json / .jsonl).
        </Typography>
      </div>
    </div>
  );
}
