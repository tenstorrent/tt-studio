// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useCallback, useEffect, useRef, useState } from "react";
import { Admonition } from "@tenstorrent/vesper/admonition";
import { Button } from "@tenstorrent/vesper/button";
import {
  Document,
  Reset,
  Spinner,
  SuccessSolid,
  Trash,
  Upload,
} from "@tenstorrent/vesper/icons";
import { ProgressBar } from "@tenstorrent/vesper/progress-bar";
import { Skeleton } from "@tenstorrent/vesper/skeleton";
import { addToast } from "@tenstorrent/vesper/toast";
import { Typography } from "@tenstorrent/vesper/typography";
import {
  deleteCustomDataset,
  fetchCustomDatasetContent,
  fetchCustomDatasets,
  uploadCustomDataset,
  type CustomDataset,
} from "@/src/api/trainingApi";
import {
  buildSampledPreview,
  DatasetParseError,
  parseDatasetFile,
  type DatasetPreview as DatasetPreviewData,
} from "@/src/components/training/datasetPreview";
import { cn } from "@/src/lib/utils";
import { formatFileSize } from "@/src/vesper/utils/format";
import { formatJobTime } from "../utils";
import { DatasetDropzone } from "./dataset-dropzone";
import { DatasetPreview } from "./dataset-preview";

// Upload cap, mirrors the backend's MAX_DATASET_UPLOAD_BYTES.
const MAX_UPLOAD_BYTES = 200 * 1024 * 1024;
// Files at or below this size are read in full for an exact preview.
const PREVIEW_FULL_READ_BYTES = 25 * 1024 * 1024;
// Larger files: only this leading slice is read for a sampled preview.
const PREVIEW_SAMPLE_BYTES = 2 * 1024 * 1024;

type Phase = "idle" | "reading" | "parsing" | "ready" | "error";

// What the current preview is showing: a freshly selected local file (which can
// still be uploaded) or a dataset already stored on the server (already saved,
// so the "Save for fine-tuning" action is disallowed).
type PreviewSource = "file" | "existing";

function apiErrorOr(err: unknown, fallback: string): string {
  return (
    (err as { response?: { data?: { error?: string } } })?.response?.data
      ?.error || fallback
  );
}

/**
 * Upload a dataset file and preview it, or pick one already uploaded to the
 * training volume to preview or remove.
 */
export function DatasetPanel() {
  const [file, setFile] = useState<File | null>(null);
  const [phase, setPhase] = useState<Phase>("idle");
  const [progress, setProgress] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [preview, setPreview] = useState<DatasetPreviewData | null>(null);
  const [previewSource, setPreviewSource] = useState<PreviewSource | null>(
    null
  );
  const [previewName, setPreviewName] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [uploaded, setUploaded] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const readerRef = useRef<FileReader | null>(null);

  // Previously uploaded datasets discovered on the shared training volume.
  const [datasets, setDatasets] = useState<CustomDataset[]>([]);
  const [listLoading, setListLoading] = useState(false);
  const [listError, setListError] = useState<string | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const refreshDatasets = useCallback(async () => {
    setListLoading(true);
    setListError(null);
    try {
      const list = await fetchCustomDatasets();
      setDatasets(list);
    } catch {
      setListError("Failed to load uploaded datasets.");
    } finally {
      setListLoading(false);
    }
  }, []);

  // Search the custom_datasets directory whenever the panel mounts so returning
  // to the training tab always reflects what has already been uploaded.
  useEffect(() => {
    void refreshDatasets();
  }, [refreshDatasets]);

  const reset = useCallback(() => {
    readerRef.current?.abort();
    readerRef.current = null;
    setFile(null);
    setPhase("idle");
    setProgress(0);
    setError(null);
    setPreview(null);
    setPreviewSource(null);
    setPreviewName(null);
    setUploading(false);
    setUploaded(false);
    setSelectedId(null);
  }, []);

  const handleUpload = useCallback(async () => {
    if (!file) return;
    setUploading(true);
    try {
      await uploadCustomDataset(file);
      setUploaded(true);
      addToast({
        variant: "success",
        content: `Uploaded "${file.name}" for fine-tuning`,
        timeout: 4000,
      });
      void refreshDatasets();
    } catch (err) {
      addToast({
        variant: "danger",
        content: apiErrorOr(err, "Failed to upload dataset"),
      });
    } finally {
      setUploading(false);
    }
  }, [file, refreshDatasets]);

  const handleFileSelected = useCallback((selected: File) => {
    readerRef.current?.abort();
    setSelectedId(null);
    setFile(selected);
    setPreview(null);
    setPreviewSource(null);
    setPreviewName(selected.name);
    setError(null);
    setProgress(0);
    setUploaded(false);

    if (selected.size > MAX_UPLOAD_BYTES) {
      setPhase("error");
      setError(
        `File is too large (${(selected.size / (1024 * 1024)).toFixed(1)} MB). The limit is ${MAX_UPLOAD_BYTES / (1024 * 1024)} MB.`
      );
      return;
    }

    // Large files: preview a leading slice; the whole file is still uploaded.
    if (selected.size > PREVIEW_FULL_READ_BYTES) {
      setPhase("reading");
      selected
        .slice(0, PREVIEW_SAMPLE_BYTES)
        .text()
        .then((chunk) => {
          setProgress(100);
          setPhase("parsing");
          setTimeout(() => {
            setPreview(buildSampledPreview(chunk));
            setPreviewSource("file");
            setPhase("ready");
          }, 0);
        })
        .catch(() => {
          setPhase("error");
          setError("Failed to read the file.");
        });
      return;
    }

    setPhase("reading");

    const reader = new FileReader();
    readerRef.current = reader;

    reader.onprogress = (event) => {
      if (event.lengthComputable) {
        setProgress(Math.round((event.loaded / event.total) * 100));
      }
    };

    reader.onerror = () => {
      setPhase("error");
      setError("Failed to read the file.");
      readerRef.current = null;
    };

    reader.onload = () => {
      setProgress(100);
      setPhase("parsing");
      // Defer parsing so the "Parsing…" state paints before the (potentially
      // blocking) JSON.parse runs on the main thread.
      setTimeout(() => {
        try {
          const text = String(reader.result ?? "");
          const parsed = parseDatasetFile(text);
          setPreview(parsed);
          setPreviewSource("file");
          setPhase("ready");
        } catch (err) {
          const message =
            err instanceof DatasetParseError
              ? err.message
              : "Could not parse the dataset file.";
          setPhase("error");
          setError(message);
        } finally {
          readerRef.current = null;
        }
      }, 0);
    };

    reader.readAsText(selected);
  }, []);

  // Delete the dataset currently being previewed, removing it from the training
  // volume, then clear the preview and refresh the list.
  const handleDelete = useCallback(async () => {
    if (!selectedId) return;
    const name = previewName ?? selectedId;
    setDeleting(true);
    try {
      await deleteCustomDataset(selectedId);
      addToast({
        variant: "success",
        content: `Removed "${name}"`,
        timeout: 4000,
      });
      reset();
      await refreshDatasets();
    } catch (err) {
      addToast({
        variant: "danger",
        content: apiErrorOr(err, "Failed to delete dataset"),
      });
    } finally {
      setDeleting(false);
    }
  }, [selectedId, previewName, reset, refreshDatasets]);

  // Preview a dataset that is already stored on the server. It is already saved,
  // so uploading it again is disallowed (no "Save for fine-tuning" button).
  // Clicking the dataset that is already being previewed collapses the preview.
  const handleSelectExisting = useCallback(
    async (dataset: CustomDataset) => {
      if (selectedId === dataset.id) {
        reset();
        return;
      }
      readerRef.current?.abort();
      readerRef.current = null;
      setFile(null);
      setUploaded(false);
      setError(null);
      setProgress(0);
      setPreview(null);
      setPreviewSource(null);
      setPreviewName(dataset.name);
      setSelectedId(dataset.id);
      setPhase("parsing");

      try {
        const { text, sampled } = await fetchCustomDatasetContent(dataset.id);
        const parsed = sampled
          ? buildSampledPreview(text)
          : parseDatasetFile(text);
        setPreview(parsed);
        setPreviewSource("existing");
        setPhase("ready");
      } catch (err) {
        let message = "Could not load the dataset.";
        if (err instanceof DatasetParseError) {
          message = err.message;
        } else {
          // Fetched as text, so an error body may arrive as a JSON string; handle both.
          const data = (err as { response?: { data?: unknown } })?.response
            ?.data;
          if (typeof data === "string") {
            try {
              message =
                (JSON.parse(data) as { error?: string })?.error || message;
            } catch {
              /* keep generic message */
            }
          } else {
            const apiError = (data as { error?: string })?.error;
            if (apiError) message = apiError;
          }
        }
        setPhase("error");
        setError(message);
      }
    },
    [selectedId, reset]
  );

  const isBusy = phase === "reading" || phase === "parsing";
  const canSave = phase === "ready" && preview && previewSource === "file";

  // The preview belongs to a stored dataset when a list item is selected;
  // otherwise it belongs to a freshly picked local file. Used to place the
  // preview/busy/error blocks above (existing) or below (new upload) the
  // "or upload new" divider.
  const existingContext = selectedId !== null;

  const previewArea = (
    <>
      {isBusy && (
        <div className="flex flex-col gap-vesper-2">
          <Typography
            variant="copy-sm"
            className="flex items-center gap-vesper-2 text-vesper-text-secondary"
          >
            <Spinner className="w-4 h-4 animate-spin" />
            {phase === "reading"
              ? "Reading file…"
              : selectedId
                ? "Loading dataset…"
                : "Parsing…"}
          </Typography>
          <ProgressBar
            size="sm"
            value={phase === "parsing" ? 100 : progress}
            aria-label="Reading the dataset"
          />
        </div>
      )}

      {phase === "error" && error && (
        <Admonition variant="danger" size="sm" subtle>
          {error}
        </Admonition>
      )}

      {phase === "ready" && preview && (
        <>
          {previewName && (
            <Typography
              variant="label-md"
              className="flex items-center gap-vesper-2 text-vesper-text-primary"
            >
              <Document className="w-4 h-4 shrink-0 text-vesper-icon-tertiary" />
              <span className="truncate">{previewName}</span>
            </Typography>
          )}
          {preview.sampled && preview.rows.length === 0 ? (
            <Typography
              variant="copy-sm"
              className="text-vesper-text-secondary"
            >
              A preview sample could not be extracted from the start of this
              large file. It can still be used for fine-tuning in full.
            </Typography>
          ) : (
            <DatasetPreview preview={preview} />
          )}
          <div className="flex items-center justify-between gap-vesper-4 border-t border-vesper-border-tertiary pt-vesper-4">
            {previewSource === "existing" ? (
              <>
                <Typography
                  variant="copy-sm"
                  className="flex items-center gap-vesper-2 text-vesper-text-success"
                >
                  <SuccessSolid className="w-4 h-4 text-vesper-icon-success" />
                  Already saved for fine-tuning
                </Typography>
                <Button
                  type="button"
                  variant="danger"
                  iconLeft={
                    deleting ? <Spinner className="animate-spin" /> : <Trash />
                  }
                  onClick={handleDelete}
                  disabled={deleting}
                >
                  Remove dataset
                </Button>
              </>
            ) : (
              <div className="ml-auto flex items-center gap-vesper-4">
                {uploaded && (
                  <Typography
                    variant="copy-sm"
                    className="flex items-center gap-vesper-2 text-vesper-text-success"
                  >
                    <SuccessSolid className="w-4 h-4 text-vesper-icon-success" />
                    Available for fine-tuning
                  </Typography>
                )}
                <Button
                  type="button"
                  variant="primary"
                  iconLeft={
                    uploading ? (
                      <Spinner className="animate-spin" />
                    ) : (
                      <Upload />
                    )
                  }
                  onClick={handleUpload}
                  disabled={uploading || uploaded || !canSave}
                >
                  {uploaded ? "Uploaded" : "Save for fine-tuning"}
                </Button>
              </div>
            )}
          </div>
        </>
      )}
    </>
  );

  return (
    <section
      data-tour="dataset-upload-panel"
      aria-labelledby="dataset-panel-title"
      className="flex flex-col gap-vesper-6 rounded-vesper-4 bg-vesper-background-secondary p-vesper-6"
    >
      <div className="flex flex-col gap-vesper-1">
        <Typography
          as="h2"
          id="dataset-panel-title"
          variant="heading-xs"
          className="text-vesper-text-primary"
        >
          Custom dataset upload
        </Typography>
        <Typography variant="copy-sm" className="text-vesper-text-secondary">
          Upload a dataset JSON file, or select a previously uploaded one to
          preview its contents.
        </Typography>
      </div>

      {/* Previously uploaded datasets */}
      <div
        className="flex flex-col gap-vesper-3"
        data-tour="dataset-uploaded-list"
      >
        <div className="flex items-center justify-between gap-vesper-4">
          <Typography
            as="h3"
            variant="label-md"
            className="text-vesper-text-secondary"
          >
            Uploaded datasets
          </Typography>
          <Button
            type="button"
            size="xs"
            variant="ghost"
            iconLeft={<Reset className={cn(listLoading && "animate-spin")} />}
            onClick={() => void refreshDatasets()}
            disabled={listLoading}
          >
            Refresh
          </Button>
        </div>

        {listError && (
          <Admonition variant="danger" size="sm" subtle>
            {listError}
          </Admonition>
        )}

        {listLoading && datasets.length === 0 ? (
          <Skeleton height={56} className="rounded-vesper-2" />
        ) : datasets.length === 0 ? (
          <div className="rounded-vesper-2 border border-dashed border-vesper-border-primary px-vesper-4 py-vesper-6 text-center">
            <Typography
              variant="copy-sm"
              className="text-vesper-text-secondary"
            >
              No datasets uploaded yet.
            </Typography>
          </div>
        ) : (
          <ul className="max-h-56 overflow-auto rounded-vesper-2 border border-vesper-border-secondary bg-vesper-background-primary p-vesper-1">
            {datasets.map((dataset) => {
              const isSelected = selectedId === dataset.id;
              return (
                <li key={dataset.id}>
                  <button
                    type="button"
                    aria-pressed={isSelected}
                    onClick={() => void handleSelectExisting(dataset)}
                    disabled={isBusy}
                    className={cn(
                      "flex w-full items-center gap-vesper-3 rounded-vesper-1 px-vesper-3 py-vesper-2 text-left transition-colors duration-vesper-fast",
                      "hover:bg-vesper-state-neutral-hover",
                      "disabled:cursor-not-allowed disabled:opacity-60",
                      isSelected && "bg-vesper-tint-neutral-300"
                    )}
                  >
                    <Document className="w-4 h-4 shrink-0 text-vesper-icon-tertiary" />
                    <span className="min-w-0 flex-1 flex flex-col">
                      <Typography
                        as="span"
                        variant="copy-sm"
                        className="truncate text-vesper-text-primary"
                      >
                        {dataset.name}
                      </Typography>
                      <Typography
                        as="span"
                        variant="copy-xs"
                        className="text-vesper-text-secondary"
                      >
                        {[
                          dataset.size_bytes !== undefined
                            ? formatFileSize(dataset.size_bytes)
                            : "",
                          dataset.modified_at
                            ? formatJobTime(dataset.modified_at)
                            : "",
                        ]
                          .filter(Boolean)
                          .join(" · ")}
                      </Typography>
                    </span>
                    {isSelected && (
                      <SuccessSolid className="w-4 h-4 shrink-0 text-vesper-icon-success" />
                    )}
                  </button>
                </li>
              );
            })}
          </ul>
        )}

        {/* Preview for a previously uploaded dataset renders here, above the
            "or upload new" divider. */}
        {existingContext && previewArea}
      </div>

      <div className="flex items-center gap-vesper-3">
        <div className="flex-1 border-t border-vesper-border-tertiary" />
        <Typography
          variant="label-xs-mono"
          className="uppercase text-vesper-text-tertiary"
        >
          or upload new
        </Typography>
        <div className="flex-1 border-t border-vesper-border-tertiary" />
      </div>

      <DatasetDropzone
        file={file}
        onFileSelected={handleFileSelected}
        onClear={reset}
        disabled={isBusy}
      />

      {/* Preview for a freshly selected local file renders here, below the
          upload field. */}
      {!existingContext && previewArea}
    </section>
  );
}
